import sqlite3, json, os, subprocess, hashlib, datetime
def run(cmd):
    p=subprocess.run(cmd,shell=True,capture_output=True,text=True)
    return {"stdout":(p.stdout or "").strip(),"stderr":(p.stderr or "").strip()[:200],"rc":p.returncode}
out={"captured_at":datetime.datetime.now(datetime.timezone.utc).isoformat()}
p="/var/lib/vanilla-dream-radio/platform.db"
c=sqlite3.connect("file:"+p+"?mode=ro",uri=True); c.row_factory=sqlite3.Row
out["platform_quick_check"]=c.execute("pragma quick_check").fetchone()[0]
def rows(q): return [dict(r) for r in c.execute(q)]
out["platform"]={
 "accounts":rows("select id,username,role,can_create,revoked_at,revision,created_at from accounts order by created_at,id"),
 "stations":rows("select id,slug,name,visible,desired_state,observed_state,maintenance,revision,deleting,provision_state,port,data_dir,created_at from stations order by created_at,id"),
 "station_admins":rows("select account_id,station_id,granted_at from station_admins order by account_id,station_id"),
 "invitations":rows("select id,created_by,station_ids,can_create,created_at,expires_at,accepted_at,accepted_by,revoked_at from invitations order by created_at,id"),
 "sessions":rows("select id,account_id,created_at,expires_at from sessions order by created_at,id"),
 "password_reset_tokens":rows("select id,account_id,created_by,created_at,expires_at,used_at,revoked_at from password_reset_tokens"),
 "slug_history":rows("select slug,station_id,first_used_at,last_used_at,released_at,previous_station_id from slug_history order by slug"),
 "idempotency_keys":rows("select scope,idempotency_key,account_id,status_code,created_at,expires_at from idempotency_keys order by created_at"),
 "disk_reservations":rows("select * from disk_reservations"),
 "platform_settings":rows("select * from platform_settings order by key"),
 "station_anu_state":rows("select * from station_anu_state order by station_id"),
 "platform_operations":rows("select * from platform_operations order by created_at"),
 "audit":dict(c.execute("select count(*) as count,max(id) as max_id,max(at) as last_at from audit_log").fetchone()),
 "backups":dict(c.execute("select count(*) as count from backups").fetchone()) if c.execute("select 1 from sqlite_master where type='table' and name='backups'").fetchone() else None,
}
c.close()
vp="/srv/vanilla-dream-radio/stations/st_105239ab2e39/app.db"
vc=sqlite3.connect("file:"+vp+"?mode=ro",uri=True); vc.row_factory=sqlite3.Row
out["vanilla"]={
 "quick_check":vc.execute("pragma quick_check").fetchone()[0],
 "schema_version":vc.execute("pragma user_version").fetchone()[0],
 "tables":[r[0] for r in vc.execute("select name from sqlite_master where type='table' order by name")],
 "tracks":vc.execute("select count(*) from tracks").fetchone()[0],
 "playlists":rows if False else [dict(r) for r in vc.execute("select id,name,system,shuffle,repeat_mode,created_at,updated_at from playlists order by id")],
 "playlist_tracks":vc.execute("select count(*) from playlist_tracks").fetchone()[0],
 "history_count":vc.execute("select count(*) from history").fetchone()[0],
 "playback_operations_count":vc.execute("select count(*) from playback_operations").fetchone()[0],
 "settings_selected":[dict(r) for r in vc.execute("select key,value from settings where key in ('bitrate','default_transition','desired_state','public_base_url','schedule_enabled','station_name','timezone') order by key")],
}
vc.close()
out["pids"]={
 "api":run("systemctl show -p MainPID --value vanilla-dream-radio-api")["stdout"],
 "station_backend":run("systemctl show -p MainPID --value vanilla-dream-radio-station@st_105239ab2e39")["stdout"],
 "liquidsoap":run("systemctl show -p MainPID --value vanilla-dream-radio-liquidsoap@st_105239ab2e39")["stdout"],
 "icecast":run("systemctl show -p MainPID --value vanilla-dream-radio-icecast")["stdout"],
 "adminbot":run("systemctl show -p MainPID --value admin_bot")["stdout"],
}
out["services"]=run("systemctl is-active vanilla-dream-radio-api vanilla-dream-radio-provision vanilla-dream-radio-icecast admin_bot vanilla-dream-radio-station@st_105239ab2e39 vanilla-dream-radio-liquidsoap@st_105239ab2e39 | tr '\\n' ' '")["stdout"]
out["timers"]=run("systemctl is-active vanilla-dream-radio-dns-monitor.timer vanilla-dream-radio-dnshe-renew.timer vanilla-dream-radio-backup.timer | tr '\\n' ' '")["stdout"]
out["release"]={
 "symlink":run("readlink -f /opt/vanilla-dream-radio/current")["stdout"],
 "version":run("cat /opt/vanilla-dream-radio/current/VERSION")["stdout"],
 "git_head":run("git -C /opt/vanilla-dream-radio/current log -1 --format=%H")["stdout"],
}
out["resources"]={
 "srv_dirs":run("ls -1 /srv/vanilla-dream-radio/stations")["stdout"].splitlines(),
 "etc_dirs":run("ls -1 /etc/vanilla-dream-radio/stations")["stdout"].splitlines(),
 "vdradio_users":run("getent passwd | awk -F: '/^vdradio/{print $1}' | sort")["stdout"].splitlines(),
}
out["gateway_public"]=run("curl --noproxy '*' -s http://127.0.0.1:8100/api/public/stations")
out["adminbot_health"]=run("curl --noproxy '*' -sS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/healthz")["stdout"]
print(json.dumps(out,ensure_ascii=False))
