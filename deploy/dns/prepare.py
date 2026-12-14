"""Stage radio-only BIND configuration snippets; never start named or publish DNS."""

from __future__ import annotations

import argparse
import ipaddress
from pathlib import Path
import re
import stat
import subprocess

# The private cache directory BIND runs in. It must stay writable for the
# daemon user because journals and managed keys are written there, so the
# versioned configuration under /etc/bind is never made writable instead.
CACHE_DIRECTORY = "/var/cache/bind"
WRAPPER_HEADER = "// Vanilla Dream Radio hidden primary. Generated config kept under /etc/bind."


def hostname(value: str) -> str:
    name = value.lower().removesuffix(".")
    if (
        len(name) > 253
        or "." not in name
        or not name[-1:].isalnum()
        or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in name.split(".")
        )
    ):
        raise argparse.ArgumentTypeError("Use a fully qualified ASCII DNS hostname.")
    return name


def address(value: str) -> str:
    try:
        parsed = ipaddress.ip_address(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Use a single IP address.") from None
    if '%' in value or parsed.is_unspecified or parsed.is_multicast:
        raise argparse.ArgumentTypeError("Use a unicast IP address.")
    return str(parsed)


def bind_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def acl_for(source: str, key_name: str | None) -> str:
    """Match an exact source address and, when present, its TSIG key."""
    # BIND ARM §7.2. A negative nested match resumes the outer list. Group
    # each IP AND key pair so a mismatch can continue to the next peer.
    address_match = f"!{{ !{source}; any; }}"
    if key_name:
        return f"{{ {address_match}; key {bind_quote(key_name)}; }};"
    return f"{source};"


def render(
    zone: str,
    serial: int,
    primary: str,
    origin: str,
    mname: str,
    rname: str,
    peers: list[tuple[str, str, str, str | None]],
    base_dir: Path,
    cache_directory: str = CACHE_DIRECTORY,
) -> dict[str, str]:
    names = "".join(f"@ 3600 IN NS {ns}.\n" for ns in dict.fromkeys(peer[0] for peer in peers) if ns != '-')
    primary_ip = ipaddress.ip_address(primary)
    hidden_record = "AAAA" if primary_ip.version == 6 else "A"
    records = (
        f"$ORIGIN {zone}.\n"
        "$TTL 300\n"
        f"@ IN SOA {mname}. {rname}. ( {serial} 3600 900 1209600 300 )\n"
        f"{names}"
        f"@ IN A {origin}\n"
        f"{mname}. IN {hidden_record} {primary}\n"
    )
    base = str(base_dir.resolve())
    zone_keys: list[str] = []
    transfer_acl: list[str] = []
    also_notify: list[str] = []
    secondary_files: dict[str, str] = {}

    for ns, xfr_source, notify_target, key_name in peers:
        key_include = ""
        key_entry = ""
        if key_name:
            key_path = f"{base}/keys/{key_name}.conf"
            key_include = f"include {bind_quote(key_path)};\n"
            key_entry = f" key {bind_quote(key_name)}"
        zone_keys.append(key_include)
        transfer_acl.append(acl_for(xfr_source, key_name))
        if notify_target != '-':
            also_notify.append(f"{notify_target}{key_entry};")

        notify_acl = acl_for(primary, key_name)
        secondary_files[f"secondary-{xfr_source}.conf"] = (
            key_include
            + f'zone {bind_quote(zone)} {{\n'
            + "    type secondary;\n"
            + "    allow-query { any; };\n"
            + f"    file {bind_quote(f'/var/cache/bind/vanilla-dream/{zone}.db')};\n"
            + f"    primaries {{ {primary}{key_entry}; }};\n"
            + f"    transfer-source{'-v6' if primary_ip.version == 6 else ''} {xfr_source};\n"
            + "    request-ixfr yes;\n"
            + f"    allow-notify {{ {notify_acl} }};\n"
            + "    allow-transfer { none; };\n"
            + "    notify no;\n"
            + "};\n"
        )

    options = (
        f"listen-on port 53 {{ {primary if primary_ip.version == 4 else 'none'}; }};\n"
        f"listen-on-v6 port 53 {{ {primary if primary_ip.version == 6 else 'none'}; }};\n"
        f"notify-source{'-v6' if primary_ip.version == 6 else ''} {primary};\n"
        + "recursion no;\n"
        + "allow-recursion { none; };\n"
        + "allow-query-cache { none; };\n"
        + "allow-query { none; };\n"
        + "allow-transfer { none; };\n"
    )
    zones = "".join(dict.fromkeys(zone_keys))
    zones += (
        f'zone {bind_quote(zone)} {{\n'
        "    type primary;\n"
        "    allow-query { any; };\n"
        f"    file {bind_quote(f'{base}/radio.zone')};\n"
        "    allow-update { none; };\n"
        "    ixfr-from-differences yes;\n"
        f"    allow-transfer {{ {' '.join(dict.fromkeys(transfer_acl))} }};\n"
        "    notify explicit;\n"
        f"    also-notify {{ {' '.join(dict.fromkeys(also_notify))} }};\n"
        "};\n"
    )
    # Offline validation keeps the versioned directory as working directory so
    # it also works on a staging host that has no BIND cache directory.
    primary_check = (
        "options {\n"
        f"    directory {bind_quote(base)};\n"
        + f"    include {bind_quote(f'{base}/primary.options.conf')};\n"
        + "};\n"
        + f"include {bind_quote(f'{base}/primary.zones.conf')};\n"
    )
    # The configuration the daemon actually reads. Includes are absolute, so it
    # is only valid in the versioned directory it was generated for.
    primary = (
        WRAPPER_HEADER + "\n"
        "options {\n"
        f"    directory {bind_quote(cache_directory)};\n"
        "    dnssec-validation no;\n"
        "    version none;\n"
        f"    include {bind_quote(f'{base}/primary.options.conf')};\n"
        "};\n"
        f"include {bind_quote(f'{base}/primary.zones.conf')};\n"
    )
    result = {
        "radio.zone": records,
        "primary.options.conf": options,
        "primary.zones.conf": zones,
        "primary.conf": primary,
        "check-primary.conf": primary_check,
    }
    result.update(secondary_files)
    for _, ns, _, _ in peers:
        result[f"check-secondary-{ns}.conf"] = (
            "options { recursion no; allow-recursion { none; }; "
            "allow-query-cache { none; }; };\n"
            f"include {bind_quote(f'{base}/secondary-{ns}.conf')};\n"
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="New or matching staging directory")
    parser.add_argument("--zone", type=hostname, required=True)
    parser.add_argument("--serial", type=int, required=True)
    parser.add_argument("--primary", type=address, required=True, help="Hidden Primary listen IP")
    parser.add_argument("--origin", type=address, required=True, help="VPS IPv4 for the apex A record")
    parser.add_argument("--mname", type=hostname, help="SOA MNAME; defaults to hidden-primary.<zone>")
    parser.add_argument("--rname", type=hostname, required=True, help="Approved public SOA mailbox in DNS form")
    parser.add_argument(
        "--peer", nargs=4, action="append", required=True,
        metavar=("NS", "XFR_SOURCE_IP", "NOTIFY_IP", "TSIG_NAME_OR_DASH"),
        help="Use - for a pending NS, unsupported NOTIFY, or an IP-only transfer ACL.",
    )
    parser.add_argument("--previous", type=Path, help="Previous generated zone for serial comparison")
    parser.add_argument(
        "--cache-directory", type=Path, default=Path(CACHE_DIRECTORY),
        help="BIND working directory in the generated primary.conf (default /var/cache/bind)",
    )
    parser.add_argument("--check", action="store_true", help="Run offline named-checkzone/named-checkconf")
    args = parser.parse_args()

    if not 0 < args.serial < 2**32:
        parser.error("Use an SOA serial between 1 and 4294967295.")
    origin_ip = ipaddress.ip_address(args.origin)
    if origin_ip.version != 4:
        parser.error("The public radio origin is an A record; enter its verified IPv4 address.")
    primary_ip = ipaddress.ip_address(args.primary)
    try:
        peers = []
        for ns_value, source_value, target_value, key_value in args.peer:
            ns = hostname(ns_value) if ns_value != '-' else '-'
            source = address(source_value)
            target = address(target_value) if target_value != '-' else '-'
            if (ipaddress.ip_address(source).version != primary_ip.version
                    or (target != '-' and ipaddress.ip_address(target).version != primary_ip.version)):
                parser.error("Each secondary endpoint must use the same IP family as the primary.")
            key_name = None if key_value == "-" else hostname(key_value)
            peers.append((ns, source, target, key_name))
    except argparse.ArgumentTypeError as error:
        parser.error(str(error))
    if all(peer[0] == '-' for peer in peers):
        parser.error('At least one public NS is required for a valid zone.')
    keys = {}
    for ns, source, target, key_name in peers:
        if keys.setdefault(source, key_name) != key_name:
            parser.error('Conflicting transfer policies for one source.')
        if ns == args.zone or ns.endswith("." + args.zone):
            parser.error("Secondary NS names must be outside the radio zone.")
        if source == args.primary or target == args.primary:
            parser.error("Secondary endpoints must be distinct from the primary.")
        if key_name and (len(key_name) > 200 or "/" in key_name):
            parser.error("TSIG name is not safe for a key filename.")

    mname = args.mname or f"hidden-primary.{args.zone}"
    rname = args.rname
    if not mname.endswith("." + args.zone) or len(mname) > 253:
        parser.error("SOA MNAME must be inside the configured zone.")
    if mname in {peer[0] for peer in peers}:
        parser.error("The Hidden Primary MNAME must not appear in the public NS set.")

    stage = args.directory.absolute()
    if stage.exists() and (stage.is_symlink() or not stage.is_dir()):
        parser.error("Stage path must be a plain directory.")
    if not args.cache_directory.is_absolute() or "\n" in str(args.cache_directory):
        parser.error("--cache-directory must be an absolute path without line breaks.")
    stage.mkdir(mode=0o700, parents=True, exist_ok=True)
    files = render(
        args.zone, args.serial, args.primary, args.origin, mname, rname, peers, stage, str(args.cache_directory)
    )
    if args.previous:
        old = args.previous.read_text(encoding='ascii')
        match = re.search(r'^@ IN SOA \S+ \S+ \( (\d+) ', old, re.M)
        if not match or not old.startswith(f'$ORIGIN {args.zone}.\n'):
            parser.error('Use the previous generated zone for this domain.')
        if old != files['radio.zone'] and not 0 < (args.serial - int(match[1])) % 2**32 < 2**31:
            parser.error('Advance the SOA serial for changes and rollbacks.')
    for name, text in files.items():
        path = stage / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.read_text(encoding="ascii") != text)):
            parser.error("Staged configuration differs. Use a new directory and advance the serial.")
    for name, text in files.items():
        path = stage / name
        if not path.exists():
            with path.open("x", encoding="ascii", newline="\n") as output:
                output.write(text)
            path.chmod(0o600 if name.startswith("check-") else 0o644)
    print(f"Staged zone {args.zone}, serial {args.serial}, {len(keys)} transfer source(s).")
    print(f"Daemon configuration: {stage / 'primary.conf'}")

    if args.check:
        for _, _, _, key_name in peers:
            if key_name:
                key = stage / "keys" / f"{key_name}.conf"
                if key.parent.is_symlink() or key.is_symlink() or not key.is_file():
                    parser.error(f"Missing TSIG include {key.relative_to(stage)}.")
                # The daemon identity reads the key through its group, so the
                # deployed mode is 0640 root:bind. Anything wider is refused.
                if stat.S_IMODE(key.stat().st_mode) & 0o037:
                    parser.error(
                        f"TSIG include {key.relative_to(stage)} must be 0600 or 0640 for the BIND group."
                    )
        commands = [
            ["named-checkzone", args.zone, str(stage / "radio.zone")],
            ["named-checkconf", "-z", str(stage / "check-primary.conf")],
        ]
        commands.extend(
            ["named-checkconf", "-z", str(stage / f"check-secondary-{ns}.conf")]
            for ns in keys
        )
        for command in commands:
            try:
                subprocess.run(command, cwd=stage, check=True, timeout=15, capture_output=True)
            except (OSError, subprocess.SubprocessError) as error:
                parser.error(f"{command[0]} failed for {command[-1]}; check the BIND files and key includes.")
        print("Offline zone and configuration checks passed; no DNS daemon was started.")


if __name__ == "__main__":
    main()
