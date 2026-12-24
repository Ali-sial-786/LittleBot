# Traffic: "how long to get to work?"

Ask LittleBot about a drive and it tells you how long it takes right now, with the traffic:

* "Hey LittleBot, what's the traffic like to work?"
* "How long to get to the airport?"
* "What's the traffic from work to daycare?"
* "Is the highway busy on the way to Grandma's?"

It answers in one or two short sentences: the time now, how that compares with a usual day, and the main road.
For example:

> "The drive to work takes about 32 minutes right now, 8 minutes more than usual. The best way is along the QEW."

A traffic card goes up on the screen at the same time: the time now in big numbers, a coloured label for the delay
(green for no delay, orange for a little slow, red for heavy), the main road, the usual time, the distance and which
service answered.

If you don't say where the drive starts, it starts at home.

Not tried on the robot yet. It was built and tested against stand-ins for the traffic services, because no key was
available while it was written. See [What has not been checked](#what-has-not-been-checked).

## What it costs

LittleBot needs a key from one traffic service to read a time out. You only need one. Here is the plain picture,
from each service's own pricing page as read in December 2026. Prices change, so look at the page before you sign up.

| Way | What you need | Cost | What you get |
|-----|---------------|------|--------------|
| **TomTom** (the free way) | A TomTom account. No card. | Free. Each month TomTom gives 20,000 route requests and 2,500 place searches at no charge. | The time now, the usual time, the delay, the main road, the distance |
| **Google Maps** | A Google Cloud project with a billing account. That means a card on file. | The first 5,000 traffic requests each month are free. After that, 10 US dollars for each 1,000. A family asking a few times a day stays far inside the free part, but Google can charge the card if the use ever goes over. | The same, from Google Maps' own traffic |
| **No key** | Nothing | Free | Google Maps' directions open on LittleBot's screen. LittleBot can't read the time out. A grown-up has to ask. |

So: nothing has to be bought. TomTom's key is free and needs no card, and it is the one to start with.

Where the numbers come from:

* TomTom: <https://docs.tomtom.com/pricing> ("Free monthly requests per API, no credit card needed": Routing API
  20K, Search API 2.5K). The page doesn't say what happens when a month's free requests run out. LittleBot then says
  the traffic service's free requests are used up, and nothing is charged because there is no card.
* Google: <https://developers.google.com/maps/billing-and-pricing/pricing>. A traffic request is the line
  "Compute Routes Pro": 5,000 free each month, then 10 dollars per 1,000. Billing has to be switched on for the
  project before a key works at all (<https://developers.google.com/maps/documentation/routes/get-api-key>).
* HERE, another traffic service, is not built in. Its pricing pages couldn't be opened while this was written, and
  what could be found says its free plan now asks for a card.

How many requests one question uses:

* Google: one. Google finds the places itself.
* TomTom: one route request, plus one place search for each end of the drive. LittleBot remembers where a place is
  for a day, so "home" and "work" are searched once a day at most. A place saved as coordinates needs no search.
* The same drive asked again within two minutes is answered from memory and uses nothing.

## Set it up the free way: TomTom

1. On a phone or computer, open <https://my.tomtom.com/> and make an account. It asks for an email address and a
   password. It does not ask for a card.
2. Open <https://my.tomtom.com/keys>. A key is there already, called "My first API key". Copy it.
3. Open LittleBot's dashboard, then **More → Keys**. Find **TomTom**, paste the key and press **Save**. LittleBot
   tries the key once (it looks up the city of Amsterdam, nothing of yours) and tells you if TomTom refused it.
4. On the **Privacy** page, make sure **Cloud communication** is on. With it off LittleBot asks no traffic service.
5. Open **Settings** and find the **Traffic** card. Save your places (see [Saved places](#saved-places)).
6. Try it: [How to test](#how-to-test).

No restart is needed. The next question uses the key.

Two other places a key can live, if you prefer them to the Keys page ([KEYS.md](KEYS.md) says which one wins):

* the `.env` file on the robot: `TOMTOM_API_KEY=your-key`
* a key file, typed at a hidden prompt: `.venv/bin/python scripts/set_key.py tomtom`

Both of these need LittleBot restarted: `systemctl --user restart littlebot`.

## Set it up with Google Maps instead

Only do this if you want Google's own traffic and are happy to put a card on a Google Cloud account.

1. Open <https://console.cloud.google.com/> and sign in with a Google account. Make a new project (the name doesn't
   matter, "LittleBot" is fine).
2. Open **Billing** and link a billing account to the project. This is where Google asks for a card.
3. Open **APIs & Services → Library**, search for **Routes API**, open it and press **Enable**. Do the same for
   **Maps Static API**: it draws the route on a map for the traffic card. Without it the card shows the words
   alone, and the log says `traffic: map picture result=refused`. And for **Places API (New)**: it finds the
   nearest place of a name ("how long to Walmart?" is the Walmart nearest home, not any Walmart). Without it a
   place needs its town said too, and the log says `traffic: place search result=refused`.
4. Open **APIs & Services → Credentials**, press **Create credentials → API key**, and copy the key.
5. Still on the key's page, under **API restrictions**, choose **Restrict key** and tick only **Routes API**,
   **Maps Static API** and **Places API (New)**. Then the key can do nothing else if it ever leaks.
6. On LittleBot's dashboard, **More → Keys**, find **Google Maps**, paste the key and press **Save**. LittleBot tries
   it with one small request: a drive between two fixed public points near Google's offices, without traffic. That
   counts as one of the 10,000 free plain route requests of the month.
7. To be safe, open **Billing → Budgets & alerts** in the Google Cloud console and make a small budget (say 1
   dollar) with an email alert. A budget warns you. It does not stop the charges by itself.

If the Keys page says Google refused the key for the Routes API, one of steps 2, 3 or 5 is missing.

The map: each traffic answer from Google also asks for one map picture (Maps Static API has its own free monthly
allowance; check Google's pricing page). The route is drawn in green, amber or red for the traffic on the whole
drive. With TomTom the card stays words only.

The other two places for the key work here too: `GOOGLE_MAPS_API_KEY=your-key` in `.env`, or
`.venv/bin/python scripts/set_key.py google_maps`.

## With both keys, and the order

With both keys set, Google Maps is asked first. TomTom is asked only when Google refuses the key, is over its limit,
can't be reached or takes too long. A place that isn't found, or two places with no road between them, is the answer:
the other service is not asked.

To ask TomTom first, put this in `config/local.yaml` on the robot and restart LittleBot:

```yaml
traffic:
  providers: [tomtom, google]
```

The other settings (`config/default.yaml`, section `traffic`):

| Setting | Default | What it does |
|---------|---------|--------------|
| `enabled` | `true` | `false` takes the traffic tool away |
| `providers` | `[google, tomtom]` | The order the services are asked in. One without a key is skipped. |
| `map_fallback` | `true` | With no key, show Google Maps' directions in the browser view |
| `timeout_seconds` | `6` | The longest LittleBot waits before saying it couldn't get the traffic |
| `cache_minutes` | `2` | The same drive asked again within this long is answered from memory |

## With no key at all

LittleBot never makes up a driving time. With no key (or when the only key is refused) it opens Google Maps'
directions for the two places in its [browser view](BROWSER.md) and says the map is on its screen. You read the time
and see the traffic colours on the map yourself.

This uses Google Maps' ordinary website (<https://developers.google.com/maps/documentation/urls/get-started>): no key
and no cost. It follows the browser view's rules: a grown-up has to ask, the browser has to be allowed on the
Privacy page, and cloud communication has to be on. When the browser can't be used, LittleBot says that no traffic
service is set up and that a grown-up can add a key.

## Saved places

Dashboard: **Settings → Traffic → Saved places**. Each place is a name you say and an address:

| Name | Address |
|------|---------|
| home | 12 Example Street, Dundas, Ontario |
| work | 400 Example Avenue, Oakville |
| daycare | 9 Example Lane, Dundas |

* Say the name: "how long to get to **work**?", "what's the traffic from **daycare** to **home**?".
* "home" is where a drive starts when you don't say. "My house", "the office" and "my job" are understood as home
  and work too.
* Write the address with its town, the way you would type it into a map. Coordinates work too
  (`43.2664, -79.9532`) and are the most exact.
* Up to 12 places. Names are short: letters and numbers.
* The places are kept on the robot only, in its own database. They are not in a config file.

**If you save no home address**, home is the same place the weather uses (Settings → Weather & time): your town.
LittleBot then measures from the middle of that town and says so: "The drive from Hamilton to the airport takes…".
Save a place called "home" to get the time from your own door.

**A street address said out loud doesn't work, on purpose.** LittleBot takes street addresses out of what it heard
before its internet brain sees them, so "how long to 12 Example Street?" reaches the traffic tool without the
address. LittleBot then asks you to use a saved place, a place's name ("the airport", "Costco in Burlington") or a
town. Save the address under a name on the dashboard and say the name.

Distances are in miles where the roads are (the United States, the United Kingdom) and in kilometres elsewhere,
following the weather's units and home.

## What LittleBot says

| The traffic | It says |
|-------------|---------|
| Slower than usual | "The drive to work takes about 32 minutes right now, 8 minutes more than usual. The best way is along the QEW." |
| About the same | "The drive to work takes about 24 minutes right now, about the same as usual. The best way is along the QEW." |
| Quicker | "The drive to work takes about 20 minutes right now, a bit quicker than usual." |
| Heavy (20 minutes or more late, or 10 or more on a drive that then takes half as long again) | "The drive to work takes about 55 minutes right now, 30 minutes more than usual. Traffic is heavy along the QEW." |
| No home address saved | "The drive from Hamilton to Pearson Airport takes about 45 minutes right now…" |
| A place wasn't found | It says it couldn't find the place and asks for its full name or the town. |
| No key, map shown | "The map is on my screen." |
| Nothing can be asked | It says why in a few words (no key yet, cloud communication is off, the service didn't answer) and never guesses a time. |

Times are rounded to the minute, and from an hour on to the nearest five minutes ("about 1 hour and 25 minutes").
The voice may put the same facts in its own words and says road names the way people do.

## Privacy

Places and addresses are personal. What happens to them:

* **Sent:** the two places of the drive go to the one traffic service being asked, over HTTPS, and to nobody else.
  With TomTom they go to `api.tomtom.com`; with Google to `routes.googleapis.com`. If Google can't answer and TomTom
  is asked next, TomTom gets them too. With no key, they go to Google Maps' website in the robot's browser.
* **Only when allowed:** nothing is sent in offline mode or while Cloud communication is off on the Privacy page.
* **The voice's brain** knows your saved places by name only ("home", "work"). It never gets their addresses. The
  tool's answer and the card hold names, times and the road, never an address.
* **Speech-to-text** is given the names of your saved places (not "home" and "work", it knows those) so it hears
  them right. Never an address.
* **The logs** say which service was asked, how it went and how long it took. Nothing else:
  `traffic: provider=tomtom result=ok ms=412`. No place, no address, no key.
* **The keys** stay on the robot. The dashboard shows only whether a key is set and its last four characters on the
  Keys page. A key never reaches the dashboard's pages, the browser view or the logs. Google's key travels in a
  request header. TomTom only accepts its key in the request's address, so LittleBot keeps those addresses out of
  its logs.
* **The dashboard's Traffic card** shows your saved addresses back to you, because you typed them there. The
  dashboard is behind your parent password.

## How to test

On the dashboard: **Settings → Traffic → Check the traffic now**. Type where to (and where from, or leave it empty
for home) and press **Check**. It shows one line ("TomTom: 32 min now, usually 24 min, 21 km, along QEW.") and what
LittleBot would say.

From a terminal on the robot:

```bash
cd ~/LittleBot
.venv/bin/python scripts/check_traffic.py --status              # which keys are set, your saved places' names
.venv/bin/python scripts/check_traffic.py work                  # from home to work
.venv/bin/python scripts/check_traffic.py home "Pearson Airport"
.venv/bin/python scripts/check_traffic.py --provider tomtom work
```

It prints which service answered, how long that took, the time now, the usual time, the distance and the road. It
never prints a key, and a saved place shows as its name.

Then by voice: "Hey LittleBot, how long to get to work?"

## When it doesn't work

Look for lines starting with `traffic:` in LittleBot's log ([TROUBLESHOOTING.md](TROUBLESHOOTING.md) says where the
log is).

| The log says | What it means | What to do |
|--------------|---------------|------------|
| `provider=google result=ok ms=350` | Google answered | Nothing |
| `result=auth` | The service refused the key | Check the key on the Keys page. For Google: is the Routes API enabled, does the project have billing, is the key restricted to another API? The line may end with Google's own word, such as `detail=SERVICE_DISABLED`. |
| `result=limited` | Too many requests, or the month's free ones are used up | Wait, or add the other service's key |
| `result=not_found` | The service couldn't find one of the places | Say the full name with the town, or save the place with its address |
| `result=no_route` | No road between the two places | Was a name taken for a place in another country? Add the town. |
| `result=timeout` or `result=network` | No answer in time, or no internet | Check the robot's Wi-Fi |
| `provider=map result=ok` | No key, so the map was shown | Add a key to hear the time |
| `provider=map result=child` | The map wasn't opened because a child asked | A grown-up asks, or add a key |
| `traffic: not asked (cloud_off)` | Cloud communication is off | Privacy page |

"LittleBot keeps street addresses to itself": you said a street address. Save it under a name and say the name.

## What has not been checked

This was written without a real key and without the robot, so these points come from the services' documentation
and have not been seen working:

* A real answer from either service. The tests use made-up answers in the documented shape.
* What Google sends back for a place it can't find. LittleBot handles both forms the documentation allows.
* How Google words the main road (its route "description"). The voice is told to say road names naturally.
* Whether TomTom gives the main road's name in the short kind of answer LittleBot asks for. If it doesn't, the
  road is simply left out of the answer.
* Whether TomTom answers "refused" or "busy" when a month's free requests run out. LittleBot treats both the same
  way: it says so, or shows the map.
* How Google Maps' website looks and behaves in the robot's small browser (the no key way): the first visit may
  show a cookie question, and the page may be slow on the Pi.
* Google offers a "demo key" for trying its Maps services without billing
  (<https://developers.google.com/maps/demo-key>). Whether it answers traffic requests was not checked.

## For developers

| File | What it holds |
|------|---------------|
| `littlebot/info/traffic.py` | The service (`get_traffic(ctx)`): the two providers behind one `Provider` interface, saved places, the words and numbers, the log lines |
| `littlebot/skills/traffic.py` | The `get_traffic` tool for both voice pipelines, the map fallback, the card |
| `littlebot/screens/cards/traffic.py` | The traffic card (never offered to the AI: its numbers come from the service) |
| `littlebot/dashboard/routes/traffic_routes.py`, `static/js/pages/traffic_panel.js` | The Settings page's Traffic card |
| `littlebot/core/keys.py` | The two keys (`google_maps`, `tomtom`) and their checks |
| `scripts/check_traffic.py` | The terminal check |
| `tests/info/traffic_fakes.py` | Stand-ins for both services, with answers in the documented shapes |

The documentation the requests were written from:

* Google Routes API: <https://developers.google.com/maps/documentation/routes/compute_route_directions> and
  <https://developers.google.com/maps/documentation/routes/reference/rest/v2/TopLevel/computeRoutes>. A POST to
  `routes.googleapis.com/directions/v2:computeRoutes` with `routingPreference: TRAFFIC_AWARE`. The field mask is
  required: `routes.duration` (with traffic), `routes.staticDuration` (the usual time), `routes.distanceMeters`,
  `routes.description`, `geocodingResults`.
* TomTom Routing API: <https://docs.tomtom.com/routing-api/documentation/tomtom-maps/calculate-route>. A GET to
  `api.tomtom.com/routing/1/calculateRoute/{lat,lon}:{lat,lon}/json` with `traffic=true` and
  `computeTravelTimeFor=all`, which adds `historicTrafficTravelTimeInSeconds` (the usual time) to
  `travelTimeInSeconds` (now).
* TomTom Search API: <https://docs.tomtom.com/search-api/documentation/search-service/fuzzy-search>, to find each
  place first, leaning towards home.

To add another service, write a `Provider` subclass with one `route()` method, add it to `PROVIDERS`, add its key to
`core/keys.py` and `core/config.py`, and give `tests/info/traffic_fakes.py` its answers.
