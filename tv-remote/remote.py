#!/usr/bin/env python3
"""TV remote for Roku TVs and players, used from any browser on the same Wi-Fi.

Run:  python3 remote.py      (Windows: py remote.py)
Needs only Python 3.8+. No packages, no accounts, no internet.
"""
import argparse
import http.client
import ipaddress
import json
import re
import socket
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

ROKU_PORT = 8060
KEYS = {
    "Home", "Back", "Up", "Down", "Left", "Right", "Select", "Info", "Rev", "Play", "Fwd",
    "InstantReplay", "Backspace", "Enter", "Search", "VolumeUp", "VolumeDown", "VolumeMute",
    "ChannelUp", "ChannelDown", "InputTuner", "InputHDMI1", "InputHDMI2", "InputHDMI3",
    "InputHDMI4", "InputAV1", "FindRemote",
}


class RemoteError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# ---------- Roku ----------

def check_ip(ip):
    """Only talk to devices on the local network."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        raise RemoteError("bad_ip", "That isn't a valid IP address. It should look like 192.168.1.50.")
    if not addr.is_private or addr.is_unspecified:
        raise RemoteError("bad_ip", "That address isn't on your home network.")
    return str(addr)


def roku(ip, method, path, timeout=4):
    conn = http.client.HTTPConnection(check_ip(ip), ROKU_PORT, timeout=timeout)
    try:
        conn.request(method, path, body=b"" if method == "POST" else None)
        res = conn.getresponse()
        body = res.read()
        ctype = res.getheader("Content-Type", "")
    except (OSError, http.client.HTTPException):
        raise RemoteError("offline", "Can't reach the TV. Make sure it's on and on the same Wi-Fi.")
    finally:
        conn.close()
    if res.status in (401, 403):
        raise RemoteError("blocked", "The TV is blocking remote apps.")
    if not 200 <= res.status < 300:
        raise RemoteError("tv_error", "The TV returned an error (%d)." % res.status)
    return body, ctype


def parse_xml(body):
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        raise RemoteError("tv_error", "That device didn't answer like a Roku.")


def device_info(ip, timeout=4):
    root = parse_xml(roku(ip, "GET", "/query/device-info", timeout)[0])
    if root.tag != "device-info":
        raise RemoteError("tv_error", "That device didn't answer like a Roku.")

    def get(tag):
        return (root.findtext(tag) or "").strip()

    return {
        "ip": ip,
        "name": get("user-device-name") or get("friendly-device-name") or get("model-name") or "Roku",
        "model": get("model-name"),
        "isTv": get("is-tv") == "true",
        "power": get("power-mode"),
        "mode": get("ecp-setting-mode").lower(),
    }


def apps(ip):
    root = parse_xml(roku(ip, "GET", "/query/apps")[0])
    return [{"id": a.get("id"), "name": a.text or ""} for a in root.iter("app")
            if a.get("type", "appl") == "appl"]


def send_text(ip, text):
    for ch in text[:200]:
        roku(ip, "POST", "/keypress/Lit_" + quote(ch, safe=""))
        time.sleep(0.03)  # the on-screen keyboard drops letters sent too fast


def toggle_power(ip):
    on = device_info(ip)["power"] in ("PowerOn", "")
    roku(ip, "POST", "/keypress/" + ("PowerOff" if on else "PowerOn"))
    return not on


# ---------- Finding TVs ----------

def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # sends nothing, just picks the network interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def ssdp_search(wait=2.5):
    found = set()
    msg = (b'M-SEARCH * HTTP/1.1\r\nHost: 239.255.255.250:1900\r\n'
           b'Man: "ssdp:discover"\r\nMX: 1\r\nST: roku:ecp\r\n\r\n')
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _ in range(2):
            s.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + wait
        while (left := end - time.time()) > 0:
            s.settimeout(left)
            data, addr = s.recvfrom(2048)
            if b"roku" in data.lower():
                found.add(addr[0])
    except OSError:
        pass
    finally:
        s.close()
    return found


def port_open(ip):
    try:
        with socket.create_connection((ip, ROKU_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def discover():
    ips = ssdp_search()
    if not ips:  # many routers block discovery, so try every address nearby
        me = lan_ip()
        if not me.startswith("127."):
            hosts = [str(h) for h in ipaddress.ip_network(me + "/24", strict=False).hosts()]
            with ThreadPoolExecutor(64) as pool:
                ips = {h for h, ok in zip(hosts, pool.map(port_open, hosts)) if ok}
    tvs = []
    for ip in sorted(ips):
        try:
            tvs.append(device_info(ip))
        except RemoteError as e:
            if e.code == "blocked":
                tvs.append({"ip": ip, "name": "Roku", "model": "", "isTv": True,
                            "power": "", "mode": "disabled"})
    return tvs


# ---------- Web server ----------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, ctype="application/json", cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        # Plain IPs and localhost only, so an outside website can't point its name at us.
        host = self.headers.get("Host", "").rsplit(":", 1)[0]
        return host == "localhost" or re.fullmatch(r"\d+(\.\d+){3}", host) is not None

    def handle_api(self, work):
        if not self.host_ok():
            return self.reply(403, {"error": "forbidden", "message": "Open the remote by its IP address."})
        try:
            work()
        except RemoteError as e:
            self.reply(502, {"error": e.code, "message": str(e)})
        except (ConnectionError, BrokenPipeError):
            pass

    def do_GET(self):
        self.handle_api(self.get)

    def do_POST(self):
        self.handle_api(self.post)

    def get(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        ip = q.get("ip", "")
        if url.path == "/":
            self.reply(200, PAGE.encode(), "text/html; charset=utf-8")
        elif url.path == "/api/discover":
            self.reply(200, discover())
        elif url.path == "/api/info":
            self.reply(200, device_info(check_ip(ip)))
        elif url.path == "/api/apps":
            self.reply(200, apps(ip))
        elif url.path == "/api/icon" and re.fullmatch(r"[\w.\-]+", q.get("id", "")):
            body, ctype = roku(ip, "GET", "/query/icon/" + q["id"])
            if not ctype.startswith("image/"):
                raise RemoteError("tv_error", "No icon.")
            self.reply(200, body, ctype, "max-age=86400")
        else:
            self.reply(404, {"error": "not_found", "message": "Not found."})

    def post(self):
        # Browsers won't let another site send this header without permission.
        if self.headers.get("X-TV-Remote") != "1":
            return self.reply(403, {"error": "forbidden", "message": "Forbidden."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(min(size, 10000)))
            ip, value = str(data["ip"]), str(data.get("value", ""))
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.reply(400, {"error": "bad_request", "message": "Bad request."})
        result = {"ok": True}
        if self.path == "/api/key" and value in KEYS:
            roku(ip, "POST", "/keypress/" + value)
        elif self.path == "/api/power":
            result["on"] = toggle_power(ip)
        elif self.path == "/api/text":
            send_text(ip, value)
        elif self.path == "/api/launch" and re.fullmatch(r"[\w.\-]+", value):
            roku(ip, "POST", "/launch/" + value)
        else:
            return self.reply(400, {"error": "bad_request", "message": "Unknown command."})
        self.reply(200, result)


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="theme-color" content="#17181c">
<title>TV Remote</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
[hidden]{display:none!important}
body{margin:0;background:#17181c;color:#f1f1f3;font:16px/1.4 system-ui,sans-serif}
main{max-width:400px;margin:auto;padding:16px 20px 40px;display:grid;grid-template-columns:minmax(0,1fr);gap:18px}
button,input{font:inherit;color:inherit;border:0;border-radius:14px;background:#2a2c33;min-height:52px}
button{cursor:pointer;touch-action:manipulation;user-select:none;-webkit-user-select:none}
button:active,button.on{background:#444854}
button:focus-visible,input:focus-visible{outline:2px solid #b79aff;outline-offset:2px}
svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;display:block;margin:auto;pointer-events:none}
header{display:flex;gap:12px;align-items:center}
#tv{flex:1;text-align:left;padding:6px 14px;min-width:0}
#tv b,#tv small{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
small,.dim{color:#a6a8b3}
#power{width:52px;background:#c93a45}
#power:active{background:#e0505b}
.row{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
#pad{display:grid;grid-template:repeat(3,1fr)/repeat(3,1fr);aspect-ratio:1;width:min(100%,270px);margin:auto;background:#2a2c33;border-radius:50%;overflow:hidden}
#pad button{border-radius:0;background:none}
#pad button:active{background:#444854}
#pad .ok{background:#6f3fd6;border-radius:50%;font-weight:600}
#pad .ok:active{background:#8759ea}
#pad .u{grid-area:1/2}#pad .l{grid-area:2/1}#pad .ok{grid-area:2/2}#pad .r{grid-area:2/3}#pad .d{grid-area:3/2}
form{display:flex;gap:10px}
form input{flex:1;min-width:0;padding:0 14px}form button{padding:0 16px}
input::placeholder{color:#a6a8b3}
h2{font-size:15px;margin:0 0 10px;font-weight:600}
#apps{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
#apps button{padding:0;overflow:hidden;aspect-ratio:4/3;font-size:13px}
#apps img{width:100%;height:100%;object-fit:cover;display:block;pointer-events:none}
#inputs{display:flex;flex-wrap:wrap;gap:10px}#inputs button{padding:0 14px;flex:1 0 auto}
.panel{background:#22242a;border-radius:16px;padding:16px;display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
.panel p,.panel ol{margin:0}.panel ol{padding-left:20px}
#blocked{background:#4a3410}
#list{display:grid;gap:10px}#list button{text-align:left;padding:8px 14px}#list small{display:block}
#toast{position:fixed;left:16px;right:16px;bottom:20px;max-width:380px;margin:auto;background:#f1f1f3;color:#17181c;border-radius:12px;padding:12px 16px}
</style></head><body><main>
<header>
 <button id="tv"><b id="tvname">No TV connected</b><small id="tvsub">Tap to choose</small></button>
 <button id="power" aria-label="Power"><svg viewBox="0 0 24 24"><path d="M12 3v9M6.3 6.8a8 8 0 1 0 11.4 0"/></svg></button>
</header>

<section id="picker" class="panel" hidden>
 <h2 style="margin:0">Choose your TV</h2>
 <p id="scanmsg" class="dim" role="status"></p><div id="list"></div>
 <button id="scan">Search again</button>
 <form id="ipform"><input id="ip" inputmode="decimal" autocomplete="off" placeholder="Or type the TV's IP address" aria-label="TV IP address"><button>Connect</button></form>
</section>

<section id="blocked" class="panel" hidden>
 <h2 style="margin:0">Your TV is blocking this remote</h2>
 <p>Newer Rokus do this until you change one setting. Use the free Roku app on your phone, or the buttons on the TV, to open:</p>
 <ol><li>Settings &gt; System</li><li>Advanced system settings</li><li>Control by mobile apps</li><li>Network access &gt; Enabled</li></ol>
 <button id="recheck">Check again</button>
</section>

<div class="row">
 <button data-key="Back">Back</button><button data-key="Home">Home</button><button data-key="Info" aria-label="Options">Options</button>
</div>
<div id="pad">
 <button class="u" data-key="Up" data-repeat aria-label="Up"><svg viewBox="0 0 24 24"><path d="m6 15 6-6 6 6"/></svg></button>
 <button class="l" data-key="Left" data-repeat aria-label="Left"><svg viewBox="0 0 24 24"><path d="m15 6-6 6 6 6"/></svg></button>
 <button class="ok" data-key="Select">OK</button>
 <button class="r" data-key="Right" data-repeat aria-label="Right"><svg viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg></button>
 <button class="d" data-key="Down" data-repeat aria-label="Down"><svg viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg></button>
</div>
<div class="row">
 <button data-key="Rev" aria-label="Rewind"><svg viewBox="0 0 24 24"><path d="m11 6-7 6 7 6zM20 6l-7 6 7 6z"/></svg></button>
 <button data-key="Play" aria-label="Play or pause"><svg viewBox="0 0 24 24"><path d="m4 6 8 6-8 6zM16 6v12M20 6v12"/></svg></button>
 <button data-key="Fwd" aria-label="Fast forward"><svg viewBox="0 0 24 24"><path d="m13 6 7 6-7 6zM4 6l7 6-7 6z"/></svg></button>
 <button data-key="VolumeDown" data-repeat aria-label="Volume down">Vol −</button>
 <button data-key="VolumeMute">Mute</button>
 <button data-key="VolumeUp" data-repeat aria-label="Volume up">Vol +</button>
</div>
<section><h2>Type on the TV</h2>
 <form id="textform"><input id="text" maxlength="200" autocomplete="off" autocapitalize="off" placeholder="Search or password" aria-label="Text to type"><button>Send</button><button type="button" data-key="Backspace" data-repeat aria-label="Delete a letter"><svg viewBox="0 0 24 24"><path d="M9 5h12v14H9l-6-7zM12 9l6 6M18 9l-6 6"/></svg></button></form>
</section>
<section id="appbox" hidden><h2>Apps</h2><div id="apps"></div></section>
<section id="inputbox"><h2>Inputs</h2><div id="inputs">
 <button data-key="InputTuner">Live TV</button><button data-key="InputHDMI1">HDMI 1</button><button data-key="InputHDMI2">HDMI 2</button><button data-key="InputHDMI3">HDMI 3</button><button data-key="InputHDMI4">HDMI 4</button><button data-key="InputAV1">AV</button>
</div></section>
</main><div id="toast" role="alert" hidden></div>
<script>
const $ = id => document.getElementById(id);
let ip = localStorage.getItem('tvip') || '', toastTimer;

function toast(msg) {
  $('toast').textContent = msg; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 3500);
}
async function api(path, body) {
  let res;
  try {
    res = await fetch('/api/' + path, body ? {method: 'POST', body: JSON.stringify(body),
      headers: {'Content-Type': 'application/json', 'X-TV-Remote': '1'}} : {});
  } catch { throw {message: 'The remote program stopped. Start remote.py again.'}; }
  const data = await res.json();
  if (!res.ok) throw data;
  return data;
}
// One command at a time, so presses reach the TV in order.
let queue = Promise.resolve();
function send(path, value) {
  if (!ip) { openPicker(); return Promise.resolve(); }
  return queue = queue.then(() => api(path, {ip, value})).catch(e => {
    if (e.error === 'blocked') showBlocked(); else toast(e.message);
  });
}
function showBlocked() { $('blocked').hidden = false; $('blocked').scrollIntoView({block: 'nearest'}); }

for (const b of document.querySelectorAll('[data-key]')) {
  const key = b.dataset.key;
  let held = false;
  b.addEventListener('contextmenu', e => e.preventDefault());
  if (!('repeat' in b.dataset)) { b.addEventListener('click', () => send('key', key)); continue; }
  const stop = () => held = false;
  b.addEventListener('pointerdown', async e => {
    if (e.button) return;
    const token = held = {};
    await send('key', key);
    await new Promise(r => setTimeout(r, 350));
    while (held === token && ip) { await send('key', key); await new Promise(r => setTimeout(r, 90)); }
  });
  for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) b.addEventListener(ev, stop);
  b.addEventListener('click', e => { if (e.detail === 0) send('key', key); }); // keyboard press
}
$('power').onclick = () => send('power');
$('textform').onsubmit = e => {
  e.preventDefault();
  if ($('text').value) { send('text', $('text').value); if (ip) $('text').value = ''; }
};
const keymap = {ArrowUp: 'Up', ArrowDown: 'Down', ArrowLeft: 'Left', ArrowRight: 'Right', Enter: 'Select', Escape: 'Back', Backspace: 'Back', ' ': 'Play'};
addEventListener('keydown', e => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest('input')) return;
  if (e.target.closest('button') && (e.key === 'Enter' || e.key === ' ')) return;
  if (keymap[e.key]) { e.preventDefault(); send('key', keymap[e.key]); }
});

function openPicker() { $('picker').hidden = false; scan(); }
$('tv').onclick = () => $('picker').hidden ? openPicker() : $('picker').hidden = true;
$('scan').onclick = scan;
$('recheck').onclick = () => connect(ip);
$('ipform').onsubmit = e => { e.preventDefault(); connect($('ip').value.trim()); };

async function scan() {
  $('scan').disabled = true; $('list').replaceChildren(); $('scanmsg').textContent = 'Looking for TVs on your Wi-Fi…';
  try {
    const tvs = await api('discover');
    $('scanmsg').textContent = tvs.length ? 'Tap your TV to connect.' :
      "No Roku found. Make sure the TV is on and on the same Wi-Fi as the device running this remote.";
    for (const t of tvs) {
      const b = document.createElement('button'), s = document.createElement('small');
      s.textContent = [t.model, t.ip].filter(Boolean).join(' · ');
      b.append(t.name, s); b.onclick = () => connect(t.ip); $('list').append(b);
    }
  } catch (e) { $('scanmsg').textContent = e.message; }
  $('scan').disabled = false;
}
async function connect(addr) {
  try {
    const t = await api('info?ip=' + encodeURIComponent(addr));
    ip = t.ip; localStorage.setItem('tvip', ip);
    $('tvname').textContent = t.name; $('tvsub').textContent = 'Connected · ' + ip;
    $('picker').hidden = true; $('inputbox').hidden = !t.isTv;
    $('blocked').hidden = !['limited', 'disabled'].includes(t.mode);
    loadApps();
  } catch (e) {
    if (e.error === 'blocked') {
      ip = addr; localStorage.setItem('tvip', ip); $('picker').hidden = true;
      $('tvname').textContent = 'Roku'; $('tvsub').textContent = 'Blocked · ' + ip; return showBlocked();
    }
    $('tvsub').textContent = 'Not connected. Tap to choose';
    toast(e.message); if ($('picker').hidden) openPicker();
  }
}
async function loadApps() {
  $('apps').replaceChildren(); $('appbox').hidden = true;
  let list; try { list = await api('apps?ip=' + ip); } catch { return; }
  $('apps').replaceChildren(...list.map(a => {
    const b = document.createElement('button'), img = new Image();
    img.loading = 'lazy'; img.alt = a.name; img.src = `/api/icon?ip=${ip}&id=${encodeURIComponent(a.id)}`;
    img.onerror = () => b.textContent = a.name;
    b.append(img); b.onclick = () => send('launch', a.id); return b;
  }));
  $('appbox').hidden = !list.length;
}
ip ? connect(ip) : openPicker();
</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description="Roku TV remote in your browser")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    args = ap.parse_args()
    try:
        server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    except OSError as e:
        raise SystemExit("Couldn't start on port %d (%s). Try: remote.py --port 8899" % (args.port, e))
    server.daemon_threads = True
    print("TV remote is running.\n")
    print("  On this device:         http://localhost:%d" % args.port)
    print("  On a phone, same Wi-Fi: http://%s:%d\n" % (lan_ip(), args.port))
    print("Leave this window open. Press Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        import webbrowser
        threading.Timer(0.5, webbrowser.open, ["http://localhost:%d" % args.port]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
