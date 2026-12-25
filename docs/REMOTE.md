# LittleBot away from home (Tailscale)

Open LittleBot's dashboard on your phone when you aren't home: look through its camera ("did I leave the stove
on?"), see the always-recording buffer and save a clip, open photos it sends you, change settings. It works on
mobile data and on any Wi-Fi.

It uses **Tailscale**, a free private network between your own devices. Only phones and computers signed in to
**your** Tailscale account can reach LittleBot. Nothing is opened on your router, and nothing is on the public
internet. The connection is encrypted end to end (WireGuard), and the dashboard's address gets a real HTTPS
certificate.

> **Status.** Built and tested against Tailscale's real JSON output (in tests), **not yet set up on the robot**.

## How it works

```
your phone (Tailscale on)  --encrypted-->  Tailscale on LittleBot  -->  the dashboard (127.0.0.1:8765, as before)
```

* The dashboard doesn't change where it listens. Tailscale's **serve** on the robot passes requests from your
  Tailscale devices on to it, at `https://littlebot.<your-tailnet>.ts.net`.
* The dashboard's password, login lockout and every other check work exactly as at home.
* LittleBot looks at Tailscale's settings every minute (it only reads them). It answers its `.ts.net` address only
  while serve really points at the dashboard and **Funnel is off**. Funnel is Tailscale's way of putting something
  on the public internet. If Funnel is ever switched on, LittleBot refuses its `.ts.net` address and every request
  that came through Funnel, and the dashboard says so.
* The robot's screen still shows the camera sign whenever anyone watches, at home or away.

## Set it up (once)

**1. A Tailscale account.** Sign up at [tailscale.com](https://tailscale.com) (free for personal use) with the
Google, Microsoft or Apple account you like. Then, in the admin console's **DNS** page
([login.tailscale.com/admin/dns](https://login.tailscale.com/admin/dns)):

* **MagicDNS** must be on (it is, on accounts made since late 2022);
* switch on **HTTPS Certificates**. Tailscale then publishes the robot's name (for example
  `littlebot.tail1234.ts.net`) in the public certificate logs. Only the name, never anything on the robot.

**2. On LittleBot**, in a terminal (on its screen, or `ssh alisial3@littlebot.local`), one step at a time. Each step
shows its command and runs it only after you answer **y**:

```bash
cd ~/LittleBot
scripts/setup_tailscale.sh install    # Tailscale, from its official installer (sudo)
scripts/setup_tailscale.sh up         # prints a link: open it and sign in to your Tailscale account (sudo)
scripts/setup_tailscale.sh operator   # lets LittleBot read Tailscale's settings without sudo (sudo, once)
scripts/setup_tailscale.sh serve      # https://littlebot.<tailnet>.ts.net -> the dashboard
scripts/setup_tailscale.sh            # check: everything should say ok
```

It stays set after a restart. Tailscale SSH stays off.

**3. On each phone** (yours, your wife's): install the **Tailscale** app (Google Play / App Store), sign in to the
**same** Tailscale account, and switch it on. Open the address the dashboard shows (Privacy, **Away from home**) and
log in with the dashboard's password as usual. Add it to the home screen.

* **iPhone:** iOS lets only one VPN app be on at a time. Tailscale's "VPN On Demand" can switch it on by itself
  for `.ts.net` addresses (Tailscale app, Settings, VPN On Demand), as long as no other VPN app uses On Demand.
* **Android:** Tailscale can be the "Always-on VPN" (phone Settings, Network, VPN). It only carries traffic for your
  own devices, so the rest of the phone's internet is unchanged.

## What changes when it works

* **The dashboard's Away from home card** (Privacy page) says **Working** with the address, and has **Check now**.
* **The Camera page** away from home uses **Data saver**: a smaller picture (640 px) at up to 10 frames a second,
  about 0.3 MB a second instead of 4. Switch it off on the page for the full picture.
* **Photos and videos sent to a phone** ("send it to my phone") open at the Tailscale address first, so they open
  away from home too; the notification also has an **At home** button with the home Wi-Fi address, for a phone
  without Tailscale. The QR code on the screen uses the Tailscale address too.
* **Deep sleep** works from anywhere: send LittleBot into it when everybody has left the house, and wake it up from the
  phone before you look through its camera or talk to it ([POWER.md](POWER.md#88-deep-sleep)). The Raspberry Pi and
  Tailscale stay on meanwhile. (Don't shut LittleBot down from away: then only the button on the Pi switches it on.)
* **The doorbell's hook address** (Assistant page, Doorbell and cameras) lists the Tailscale address first, so a
  phone that passes Aosu alerts on keeps working when it leaves the house.

At home everything works as before: the home Wi-Fi addresses still work, with or without Tailscale.

## Switching it off

* Just away-from-home access: `scripts/setup_tailscale.sh off` (Tailscale stays connected).
* For good, whatever Tailscale says: `dashboard: {remote: off}` in `config/local.yaml`, then restart LittleBot.
  The dashboard then refuses its `.ts.net` address.
* Remove a phone or the robot from your account in Tailscale's admin console (Machines).

## Settings

`config/local.yaml`, under `dashboard:`:

| Key | Default | Meaning |
|---|---|---|
| `remote` | `auto` | `auto`: answer the `.ts.net` address while Tailscale serve points at the dashboard and Funnel is off. `off`: never |
| `remote_check_seconds` | `60` | how often LittleBot reads Tailscale's settings |
| `tailscale_command` | `tailscale` | the `tailscale` program (a name on PATH or a full path) |

## Troubleshooting

The Away from home card says what is wrong:

| It says | Do |
|---|---|
| Tailscale isn't installed | `scripts/setup_tailscale.sh install` |
| Tailscale isn't connected | `scripts/setup_tailscale.sh up` (or `sudo tailscale up`) |
| LittleBot can't read Tailscale's settings | `scripts/setup_tailscale.sh operator` |
| isn't passing the dashboard on | `scripts/setup_tailscale.sh serve`. If serve says HTTPS isn't enabled, switch on HTTPS Certificates (step 1) |
| Funnel is on | `tailscale funnel reset` on the robot, then **Check now** |
| no name (MagicDNS off?) | switch MagicDNS on in the admin console's DNS page |

The phone says the page can't be reached: is Tailscale switched on on the phone, signed in to the same account?
The Tailscale app lists LittleBot under its devices when it can see it.

Code: `littlebot/dashboard/remote.py` (reading Tailscale, the links), `deps.HostAllowlist` (the `.ts.net` name),
`app.RequestGuard` (Funnel requests refused), `routes/remote_routes.py` (the card), `scripts/setup_tailscale.sh`.
