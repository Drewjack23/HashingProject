# TV Remote

A Roku remote that runs on your own Wi-Fi. It works with Roku players and any brand of TV with Roku built in (TCL, Hisense, onn. and so on). Other TV systems aren't supported yet.

## Start it

1. Put the computer on the same Wi-Fi as the TV.
2. Run `python3 remote.py` (Windows: `py remote.py`). It needs Python 3.8 or newer and nothing else.
3. Your browser opens the remote. To use your phone, open the second address it prints.
4. Tap your TV in the list.

If Windows or macOS asks about network access, allow it on private networks. The remote has no password, so anyone on your Wi-Fi can open it while it's running.

## If the TV blocks it

Newer Rokus ignore third-party remotes until you change this on the TV:

Settings > System > Advanced system settings > Control by mobile apps > Network access > **Enabled**

Without a remote, get there with the official Roku phone app or the buttons on the TV.

## If no TV is found

- Look up the TV's IP address (Settings > Network > About, or your router's device list) and type it in.
- Guest Wi-Fi and VPNs often stop devices from seeing each other.
- Turning the TV on only works if it stays on the network while off (Fast TV Start).

## Tests

`python3 -m unittest` runs everything against a fake Roku.
