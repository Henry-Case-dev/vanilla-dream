import sqlite3,json,os,subprocess,datetime
out={"verified_at":datetime.datetime.now(datetime.timezone.utc).isoformat()}
def run(c):
 p=subprocess.run(c,shell=True,capture_output=True,text=True); return {"out":(p.stdout or "").strip(),"rc":p.returncode}
p="/var/lib/vanilla-dream-radio/platform.db"; c=sqlite3.connect("file:"+p+"?mode=ro",uri=True); c.row_factory=sqlite3.Row
out["platform_counts"]={t:c.execute(f"select count(*) from {t}").fetchone()[0] for t in ["accounts","stations","station_admins","invitations","sessions","password_reset_tokens","slug_history","idempotency_keys","platform_operations","disk_reservations","platform_settings","audit_log"]}
out["audit"]=dict(c.execute("select count(*) as count,max(id) as max_id,max(at) as last_at from audit_log").fetchone())
out["accounts"]=[{"id":r["id"],"role":r["role"],"revoked":bool(r["revoked_at"]),"revision":r["revision"],"username":r["username"]} for r in c.execute("select id,role,revoked_at,revision,username from accounts order by created_at,id")]
out["stations"]=[{"id":r["id"],"slug":r["slug"],"desired_state":r["desired_state"],"observed_state":r["observed_state"],"revision":r["revision"],"deleting":r["deleting"]} for r in c.execute("select id,slug,desired_state,observed_state,revision,deleting from stations order by created_at,id")]
out["sessions"]=[{"id":r["id"],"account_id":r["account_id"],"created_at":r["created_at"]} for r in c.execute("select id,account_id,created_at from sessions order by created_at,id")]
out["invitation_ids"]=[r["id"] for r in c.execute("select id from invitations order by created_at,id")]
out["slug_history"]=[r["slug"] for r in c.execute("select slug from slug_history order by slug")]
out["idempotency_count"]=c.execute("select count(*) from idempotency_keys").fetchone()[0]
out["audit_actions_temp_window"]={r["action"]:r["c"] for r in c.execute("select action,count(*) as c from audit_log where action in ('account.block','account.unblock','account.delete','station.delete.begin','station.delete.complete') and at >= '2026-12-16T14:00:00' group by action")}
c.close()
v="/srv/vanilla-dream-radio/stations/st_105239ab2e39/app.db"; vc=sqlite3.connect("file:"+v+"?mode=ro",uri=True); vc.row_factory=sqlite3.Row
out["vanilla"]={"quick_check":vc.execute("pragma quick_check").fetchone()[0],"schema_version":vc.execute("pragma user_version").fetchone()[0],"tracks":vc.execute("select count(*) from tracks").fetchone()[0],"playlists":[dict(r) for r in vc.execute("select id,name,system,shuffle,repeat_mode,created_at,updated_at from playlists order by id")],"playlist_tracks":vc.execute("select count(*) from playlist_tracks").fetchone()[0],"history_count":vc.execute("select count(*) from history").fetchone()[0],"playback_operations_count":vc.execute("select count(*) from playback_operations").fetchone()[0],"settings_selected":[dict(r) for r in vc.execute("select key,value from settings where key in ('bitrate','default_transition','desired_state','public_base_url','schedule_enabled','station_name','timezone') order by key")]}
vc.close()
out["pids"]={"api":run("systemctl show -p MainPID --value vanilla-dream-radio-api")["out"],"station_backend":run("systemctl show -p MainPID --value vanilla-dream-radio-station@st_105239ab2e39")["out"],"liquidsoap":run("systemctl show -p MainPID --value vanilla-dream-radio-liquidsoap@st_105239ab2e39")["out"],"icecast":run("systemctl show -p MainPID --value vanilla-dream-radio-icecast")["out"],"adminbot":run("systemctl show -p MainPID --value admin_bot")["out"]}
out["services"]=run("systemctl is-active vanilla-dream-radio-api vanilla-dream-radio-provision vanilla-dream-radio-icecast admin_bot vanilla-dream-radio-station@st_105239ab2e39 vanilla-dream-radio-liquidsoap@st_105239ab2e39 | tr '\\n' ' '")["out"]
out["timers"]=run("systemctl is-active vanilla-dream-radio-dns-monitor.timer vanilla-dream-radio-dnshe-renew.timer vanilla-dream-radio-backup.timer | tr '\\n' ' '")["out"]
out["adminbot_health"]=run("curl --noproxy '*' -sS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/healthz")["out"]
out["gateway_public"]=json.loads(run("curl --noproxy '*' -s http://127.0.0.1:8100/api/public/stations")["out"])
out["resources"]={"srv_dirs":run("ls -1 /srv/vanilla-dream-radio/stations")["out"].splitlines(),"etc_dirs":run("ls -1 /etc/vanilla-dream-radio/stations")["out"].splitlines(),"users":run("getent passwd | awk -F: '/^vdradio/{print $1}' | sort")["out"].splitlines()}
out["icecast"]=json.loads(run("curl --noproxy '*' -s http://127.0.0.1:8101/status-json.xsl")["out"])
out["backup_gone"]=not os.path.exists("/tmp/p16-prod-recheck-platform-cleanup.sqlite")
print(json.dumps(out))
