#!/usr/bin/env liquidsoap
# Vanilla Dream Radio — Liquidsoap engine script.
#
# Install path: /etc/vanilla-dream-radio/liquidsoap.liq
# Validated on Liquidsoap 2.2.4 (Ubuntu 24.04).
#
# This script only plays what the backend prepared. It never decides the next
# track, never shuffles and never repeats: the backend owns the queue, rotation,
# schedule and manual overrides. Liquidsoap owns decoding, encoding and output.
#
# Generated includes (never committed, written on the server):
#   liquidsoap.env.liq  paths, internal API token, Icecast source password
#   encoder.liq         encoder_bitrate = <int>       (rewritten by the backend)
#   station.liq         station_name / _description / _genre (rewritten by the backend)

%include "/etc/vanilla-dream-radio/liquidsoap.env.liq"
%include "/etc/vanilla-dream-radio/encoder.liq"
%include "/etc/vanilla-dream-radio/station.liq"

# Runs as the unprivileged vdradio user, never as root.
settings.init.allow_root := false
settings.log.level := 3
settings.log.file := false

# Command server: UNIX socket only, local to the machine, never published.
settings.server.socket := true
settings.server.socket.path := "#{radio_runtime_dir}/liquidsoap.sock"

# ---------------------------------------------------------------------------
# Prepared queue. The backend writes engine-queue.txt and calls vd_sync.
#
# Correlation is done by file name, not by the `annotate:` protocol: Liquidsoap
# 2.2.4 refuses `annotate:` requests for a non-root user ("Read permission
# denied"), while on_track reports the exact path it was given. The backend
# therefore materialises one symlink per position in the runtime directory
# (<queue_link_dir>/<position_id>.mp3 -> real file) and writes those paths here.
# ---------------------------------------------------------------------------
queue = request.queue(id="radio", prefetch=2)
pending = ref([])
failed = ref([])

# Last queue file applied to the engine and still waiting to start, in order.
# Each entry is { id = <position_id>, path = <queue symlink> }. The engine's
# public request.queue methods do not expose the secondary queue, so this
# projection is what vd_status reports as "prepared"; it is cross-checked
# against the engine's real primary queue and length instead of being trusted
# blindly.
prepared = ref([])
# Number of applied vd_sync calls in this engine process. It resets on restart
# and is not the backend queue revision; combine it with instance_token.
prepared_generation = ref(0)
prepared_at = ref(0.)

# Engine instance identity: the process start time is stable for one process
# and differs after a real engine restart.
instance_started = time()
instance_token = "vd-#{string(instance_started)}"

last_started_path = ref("")
last_started_at = ref(0.)

# A retryable track-start failure is retried with the original timestamp.
# After this many attempts the event is logged and dropped so an unknown or
# invalid position cannot spin forever.
max_track_start_attempts = 60

position_id_of_uri = fun (uri) -> path.remove_extension(path.basename(uri))

# A real track start is reported by the engine, not guessed from durations.
# The original engine timestamp is stored with the path so a retried event keeps
# the real start time instead of the retry time.
queue.on_track(fun (m) -> begin
  let path = m["filename"] ?? ""
  if path != "" then begin
    let stamp = time()
    pending := list.append(pending(), [{ path = path, stamp = stamp, attempts = 0 }])
    last_started_path := path
    last_started_at := stamp
    prepared := list.filter(fun (item) -> item.path != path, prepared())
  end
  end
end)

post = fun (item) -> try
  let response = http.post(radio_internal_url,
    data="f=#{item.path}&ts=#{string(item.stamp)}",
    headers=[("X-Internal-Token", radio_internal_token),
             ("Content-Type", "application/x-www-form-urlencoded")],
    timeout=2.)
  # Liquidsoap returns a response record for every HTTP status. A temporary
  # failure (5xx, timeout, throttling) is retried with the original timestamp;
  # a permanent 4xx is logged and dropped instead of spinning every 0.5 s.
  let code = response.status_code
  let retry = (code >= 500) or (code == 408) or (code == 429)
  let permanent = (code >= 400) and (code < 500) and not retry
  if permanent then
    log("track-start rejected with #{string(code)} for #{item.path}")
  end
  retry
catch _ do
  true
end

# One short-lived thread; a failed post is retried on the next tick with the
# same original timestamp until the attempt budget is exhausted.
flush = fun () -> begin
  let items = list.append(failed(), pending())
  failed := []
  pending := []
  list.iter(fun (item) ->
    if post(item) then begin
      let attempts = item.attempts + 1
      if attempts >= max_track_start_attempts then
        log("track-start gave up after #{string(attempts)} attempts for #{item.path} (#{string(item.stamp)})")
      else
        failed := list.append(failed(), [{ path = item.path, stamp = item.stamp, attempts = attempts }])
      end
    end
    end
  , items)
end

thread.run(every=0.5, fast=false, flush)

# Replace the prepared queue. Each line in the backend file is
# "<position_id>\t<absolute path>"; the reply names every request that could be
# resolved so the engine never marks an unplayable file as prepared:
#
#   OK
#   ok <position_id>
#   fail <position_id>
#   END
#
# An empty file is a valid clear ("OK" alone).
has_tab = fun (line) -> 1 < list.length(string.split(separator="\t", line))
tab_field = fun (line) -> string.split(separator="\t", line)
tab_id = fun (line) -> list.nth(default="", tab_field(line), 0)
tab_path = fun (line) -> list.nth(default="", tab_field(line), 1)

sync_apply = fun (lines) -> begin
  let clean = list.filter(has_tab, lines)
  let items = list.map(fun (line) -> begin
    let path = tab_path(line)
    let request_item = request.create(path)
    { id = tab_id(line), path = path, request = request_item, resolved = request.resolve(request_item) }
  end, clean)
  # Only correctly resolved requests may be handed to the engine. Passing an
  # unresolved request here used to let a position that the ACK reported as
  # "fail" start later from the secondary queue.
  let accepted = list.filter(fun (item) -> item.resolved, items)
  let rejected = list.filter(fun (item) -> not item.resolved, items)
  # Publish the projection before the engine transition so an immediate
  # on_track for the new queue cannot be lost; a failed transition shows up as
  # consistent=0 instead of a false positive.
  prepared := list.map(fun (item) -> { id = item.id, path = item.path }, accepted)
  prepared_generation := prepared_generation() + 1
  prepared_at := time()
  queue.set_queue(list.map(fun (item) -> item.request, accepted))
  let ok_lines = list.map(fun (item) -> "ok " ^ item.id, accepted)
  let fail_lines = list.map(fun (item) -> "fail " ^ item.id, rejected)
  let reply = string.concat(separator="\n", list.append(["OK"], list.append(ok_lines, fail_lines)))
  log("vd_sync: #{string(list.length(ok_lines))} ok, #{string(list.length(fail_lines))} fail of #{string(list.length(clean))} request(s), queue length #{string(queue.length())}")
  reply
end

server.register(description="Replace the prepared queue from the backend file", "vd_sync", fun (_) ->
  begin
    let lines = if file.exists(radio_queue_file) then file.lines(radio_queue_file) else [] end
    sync_apply(lines)
  end
)

# Read-only reconciliation view. The engine is never changed here.
#
# Sources:
#   current/current_path/primary  - verified by request.queue.current()/queue()
#   prepared/id                   - our projection: the last accepted sync minus
#                                   every on_track start already observed
#   engine_length                 - queue.length() (primary + secondary)
#   consistent                    - projection agrees with the engine's length
#                                   and primary request ids
#
# The full secondary queue order is not exposed by Liquidsoap 2.2.4, so the
# status is explicitly "partial"; nothing is guessed when it cannot be checked.
status_lines = fun () -> begin
  let current = queue.current()
  let current_path = if null.defined(current) then request.uri(null.get(current)) else "" end
  let current_text = if current_path == "" then "-" else current_path end
  let current_id = if current_path == "" then "-" else position_id_of_uri(current_path) end
  let last_text = if last_started_path() == "" then "-" else last_started_path() end
  let primary = queue.queue()
  let primary_ids = list.map(fun (request_item) -> position_id_of_uri(request.uri(request_item)), primary)
  let ids = list.map(fun (item) -> item.id, prepared())
  let engine_length = queue.length()
  let total = list.length(ids)
  let primary_prefix = list.prefix(list.length(primary_ids), ids) == primary_ids
  let consistent = (engine_length == total) and primary_prefix
  # Empty means no current instance and no prepared queue. A playing track with
  # an empty prepared window is not "empty".
  let empty = (engine_length == 0) and (not null.defined(current))
  let empty_text = if empty then "1" else "0" end
  let consistent_text = if consistent then "1" else "0" end
  let id_lines = list.map(fun (position_id) -> "id " ^ position_id, ids)
  let primary_lines = list.map(fun (position_id) -> "primary_id " ^ position_id, primary_ids)
  let head_lines = [
    "instance #{instance_token}",
    "started #{string(instance_started)}",
    "generation #{string(prepared_generation())}",
    "synced_at #{string(prepared_at())}",
    "current #{current_id}",
    "current_path #{current_text}",
    "last_started #{last_text}",
    "last_started_at #{string(last_started_at())}",
    "prepared #{string(total)}",
    "primary #{string(list.length(primary_ids))}"
  ]
  let queue_lines = list.append(head_lines, list.append(id_lines, primary_lines))
  let tail_lines = [
    "empty #{empty_text}",
    "engine_length #{string(engine_length)}",
    "consistent #{consistent_text}",
    "status partial",
    "END"
  ]
  string.concat(separator="\n", list.append(["OK"], list.append(queue_lines, tail_lines)))
end

server.register(description="Report read-only engine queue state for reconciliation", "vd_status", fun (_) ->
  status_lines()
)

# Skip the current track. The first line is "OK" only when a skip was actually
# issued; an empty source answers "EMPTY" and the backend must not claim
# success. The new head is reported when it can be derived from the prepared
# projection, or "-" when the skip leads to technical silence.
skip_lines = fun () -> begin
  let current = queue.current()
  if not null.defined(current) then
    "EMPTY\nEND"
  else begin
    let current_id = position_id_of_uri(request.uri(null.get(current)))
    let remaining = list.filter(fun (item) -> item.id != current_id, prepared())
    let primary_next = list.filter(fun (request_item) -> position_id_of_uri(request.uri(request_item)) != current_id, queue.queue())
    let head =
      if not list.is_empty(primary_next) then begin
        let [first, ...] = primary_next
        position_id_of_uri(request.uri(first))
      end
      elsif not list.is_empty(remaining) then begin
        let [first, ...] = remaining
        first.id
      end
      else "-" end
    queue.skip()
    "OK\nhead #{head}\nEND"
  end
  end
end

server.register(description="Skip the current track and report the new head", "vd_skip", fun (_) ->
  skip_lines()
)

# Empty queue means technical silence on a live mount, never a broken mount and
# never a fake "on air" music state (the backend reports no_music).
radio = fallback(track_sensitive=false, [queue, blank()])

output.icecast(%mp3(bitrate=encoder_bitrate, samplerate=44100, stereo=true),
  host="127.0.0.1",
  port=8101,
  user="source",
  password=radio_icecast_source_password,
  mount=radio_mount,
  name=station_name,
  description=station_description,
  genre=station_genre,
  url=radio_public_url,
  radio)
