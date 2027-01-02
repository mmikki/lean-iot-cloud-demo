# Changelog

Notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

The demo has no releases and no version of its own: it is used from the
latest commit of `main`. Until now, the merged pull requests are its
history. From here on, a change that someone running the demo would notice
is listed under "Unreleased", and so is each move to a new release of
[lean-c-iot-client](https://github.com/mmikki/lean-c-iot-client).

## [Unreleased]

- **Live: a site's readings within a second while somebody is looking** ([docs/site.md](docs/site.md#57-live-within-a-second-while-somebody-is-looking)).
  A button on the page **Sites** and beside the chart, or `PUT /sites/{name}/live`. It ends by itself. While nobody is looking, a site's
  reading now waits up to a minute for others, and not 5 seconds: `SITE_WAIT_S`. New readings and events pass those that waited out an
  outage. **An existing installation must be made anew,** as the database has a new column: `./demo.sh reset`, which deletes its keys and
  its data, `./demo.sh images` and `./demo.sh up`.
- **A site keeps its readings on a disk while its link to the cloud is cut** ([docs/site.md](docs/site.md#41-the-store)). The new part
  `site-store` takes them from the site's broker and sends them many at a time. They come with the time that they had at the site, each
  counted once. The cloud lets it take over by itself, and an operator can go back to one by one on the page **Sites** or with
  `PUT /sites/{name}/readings`. New alarm: `no_store`. **An existing
  installation must be made anew,** as there are new secrets, and the database has a new column: `./demo.sh reset`, which deletes
  its keys and its data, `./demo.sh images` and `./demo.sh up`.
- **The cloud takes a site's readings in batches** ([docs/site.md](docs/site.md#55-readings-in-batches)): each counts once, with the time that
  it had at the site, and by what its device was then.
  New alarms on the gateway: `readings_apart`, `readings_lost`, `store_waits` and `store_is_a_copy`. In the API, `GET /sites` has
  `store` and `apart`. **An existing installation must be made anew,** as the database has new tables and a new column:
  `./demo.sh reset`, which deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- **A site says who isn't there, and what it refused.** The page **Sites** and `GET /sites` name the site's devices that
  haven't been at its broker for five minutes. A message that the broker refused, as the device may not use its topic, is the
  new alarm `denied_at_site` on the gateway. For an existing installation: `./demo.sh down`, `./demo.sh images` and `./demo.sh up`.
- **Unusual traffic is an alarm** ([docs/data-model.md](docs/data-model.md#unusual-traffic)): `traffic_rate` for a device that sends over 5
  messages or 16 KB a second for 10 minutes, `traffic_day` for over 50 MB in a day, and `unregistered` for one that sends before it has
  registered. Nobody is held for it: a person decides. And the broker now refuses what is far beyond, for each connection. **An
  existing installation must be made anew,** as the database has a new table: `./demo.sh reset`, which deletes its keys and its data,
  `./demo.sh images` and `./demo.sh up`.
- **Restarts are counted** ([docs/data-model.md](docs/data-model.md#restarts)), each once, and the page Devices shows those of the last
  day by reason and version. A device that restarts three times in a day without being asked is the alarm `restarts`. More than 10
  devices with one in a day are `many_restarts`, which also stops the rollouts. In the API: `GET /restarts`. **An existing installation must
  be made anew,** as the database has a new table: `./demo.sh reset`, which deletes its keys and its data, `./demo.sh images` and
  `./demo.sh up`.
- The list of who trusts which CA, on the page Firmware, comes at once. It took up to a second, and kept the database busy, as
  PostgreSQL compiled the query each time: that is switched off in `compose.yaml`. For an existing installation: `./demo.sh up`.
- **A site's alarm comes back after it was over** ([docs/site.md](docs/site.md#53-the-alarms)). `site_list` and `no_site_state` stayed
  marked "Over" if the same thing happened again before somebody had closed them. And `site_list` no longer says "Over" while the newest
  list is too large to be sent. For an existing installation: `./demo.sh down`, `./demo.sh images` and `./demo.sh up`.
- **A rollout stops by itself on alarms** ([docs/software-updates.md](docs/software-updates.md#when-an-alarm-stops-it)). After its
  first devices it waits, 10 minutes unless you say otherwise, and a new alarm on a device that it has updated stops it, then and
  until the last device is ordered. So does one about the whole fleet. Whoever continues leaves that device out. If the rest
  hadn't begun, continuing now begins with the first ones again. In the API: `wait_s` in `POST /rollouts`, and the state `watching`
  with `watch_until`. **An existing installation must be made anew,** as the database has new columns: `./demo.sh reset`, which
  deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- **The whole fleet is held with one button** ([docs/data-model.md](docs/data-model.md#3-a-devices-access)), on the page Devices. It counts for
  every device within seconds, also while the worker is away, and stops every rollout. Every page says so until it is lifted, which
  takes the right to release. Each device then has what it had before. In the API: `GET /fleet`, `POST /fleet/hold` and
  `POST /fleet/lift`. **An existing installation must be made anew,** as the database has a new table: `./demo.sh reset`, which
  deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- **A release takes a stolen CA out of the boards** ([docs/production.md](docs/production.md#when-the-platform-cas-key-is-stolen)).
  The boards' CAs are in their signed firmware now. After `./demo.sh switch-ca`, `./demo.sh release 2.0.0 --security-fix` makes
  firmware that no longer trusts the stolen one, and a rollout brings it to the boards. The page Firmware says who still trusts it,
  who doesn't, and for whom it can't tell, such as the Linux devices, whose CAs are in files. In the API: `GET /cas` and
  `GET /cas/{sha256}/devices`. A release has files for two kinds of board, as a site's boards trust their gateway's CA: in
  `GET /releases`, `model` is now said of each file. **An existing installation must be made anew:** `./demo.sh reset`, which
  deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- The devices run the client's release 0.12.0. A message too large for a device, sent at QoS 1, no longer keeps out the ones after
  it over MQTT 3.1.1, and a broker can't keep a device from finding a dead connection. The demo sends neither, so you won't see a
  difference. For an existing installation: `./demo.sh down`, `./demo.sh images` and `./demo.sh up`. Its emulated boards keep their
  firmware until you roll out a new version, made with `./demo.sh release`.
- **A second CA for the platform** ([docs/production.md](docs/production.md#when-the-platform-cas-key-is-stolen)): the devices trust
  two from the start, and nothing that runs has the second one's key. After a theft of the first one's, `./demo.sh switch-ca` moves
  the broker and the worker to the second, for good. The devices come back by themselves. They still trust the first CA until an
  update takes it out of them, as above. **An existing installation must be made anew,** as its devices trust one
  CA only: `./demo.sh reset`, which deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- **A limit on what one operator changes** ([docs/data-model.md](docs/data-model.md#how-much-may-be-sent-down)): 60 changes of the
  configuration in 10 minutes, over all devices together. Above that the API answers 429, and says until when to wait. The empty map,
  which is off, is always taken. An operator who asks for more than one may send, also of commands, restarts and rollouts, is the new
  alarm `operator_limit`. **An existing installation must be made anew,** as the database has a new column: `./demo.sh reset`, which
  deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- **A limit on changes of the configuration** ([docs/data-model.md](docs/data-model.md#how-much-may-be-sent-down)): a domain of a
  device is changed at most 15 times at once, and then once each 10 minutes. Above that the API answers 429, and says until when to
  wait. The empty map, which is off, is always taken. The device's page and the API (`waits_since`) say since when a device hasn't
  taken a change, and a connected one that hasn't for 15 minutes is the new alarm `change_waits`. **An existing installation must be
  made anew,** as the database has new columns: `./demo.sh reset`, which deletes its keys and its data, `./demo.sh images` and
  `./demo.sh up`.
- **Limits on what is sent to the devices** ([docs/data-model.md](docs/data-model.md#how-much-may-be-sent-down)): a device gets at
  most 10 commands in a minute, 3 restarts in 3 hours and 3 updates in 18 hours. An operator sends at most 60 commands in a
  minute, and starts 20 restarts and 3 rollouts in an hour. Above that the API answers 429. The command that switches off is
  counted apart, and a hold and a shutting out have no limit. A device that refuses commands as too many is the new alarm
  `commands_refused`. **An existing installation must be made anew,** as the database has a new table: `./demo.sh reset`, which
  deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- **A site behind one gateway** ([docs/site.md](docs/site.md)): three emulated boards that reach the cloud only through a Linux
  gateway, `GW-0001`. They register, are configured, commanded and updated as any other device. The cloud makes the site's list
  of devices, and the site's own broker, Mosquitto, lets in nobody else. The new page **Sites** shows who waits at the door,
  and a releaser adds a device there or takes it away. In the API: `GET /sites`, `PUT /devices/{serial}/site`, and `site` to
  choose the devices of `GET /devices`. **An existing installation must be made anew,** as it has neither the new tables nor
  the gateways' CA: `./demo.sh reset`, which deletes its keys and its data, `./demo.sh images` and `./demo.sh up`.
- `DEMO_NET` is now shared by two networks, the cloud's and the site's: each has half of its addresses.
- A change of a device's configuration is refused while the device's own new content is still on its way to the cloud. Before, the
  answer was `done`, and a moment later somebody had to decide all the same. Nothing of the device's was overwritten.
- `MODEL-0001` no longer stays connected and deaf if it connects while the database is away. The broker refuses its subscription
  then, and now it asks again.
- **A device that gets too many changes of its configuration says so.** It takes 20 of a domain at once, and then one each 10
  minutes. The device's page says what its problem `config_waits` means, beside the problem and beside the change that waits:
  somebody else sends changes, and must be found.
- The devices run the client's release 0.11.0. They do each command once, and take only so many commands, restarts, updates and
  changes of the configuration. An updated board registers again after a power cut, whatever its orders are called. Since 0.8.0, a
  device that was held while it was away keeps its last messages, and sends them after its release. What was new in 0.9.0 is for a
  site behind one gateway. For an existing installation: `./demo.sh down`, `./demo.sh images` and `./demo.sh up`. Its emulated
  boards keep their firmware until you roll out a new version, made with `./demo.sh release`.
- `./demo.sh break DEMO-0002 flood`: a device that publishes more than its own
  limit allows, and says so in its health report.
- `MODEL-0001` no longer stays held after a reconnect if its registration was
  lost on the way: it sends its configuration only once that is answered. Nor
  if the answer `stored` was lost: it asks until it hears that, as the real
  client does.
- A new alarm, `quiet`: a device hasn't been connected for 36 hours, or is
  connected and its checks have stopped for as long. The devices `DEMO-...` send
  such a check twice a day. **An existing installation must be made anew,** as the
  database has new columns: `./demo.sh reset`, which deletes its keys and its
  data, `./demo.sh images` and `./demo.sh up`.
- **Batches:** up to 200 devices are held, released, shut out or let in again
  together, at a pace, on the new page **Batches** and with `POST /batches`. A
  hold counts for all of them within seconds, and their connections end a few a
  second. This too needs an installation made anew, once for both.
- An older request for a device's access no longer overrides a newer one that
  was carried out before it.
- **The broker's and the worker's certificates live for 30 days,** not a year,
  and are renewed by themselves after 20, each time with a new key. The devices
  stay connected. A late renewal is the alarm `certificate`, and
  `./demo.sh renew` renews at once. For an existing installation,
  `./demo.sh down`, `./demo.sh images` and `./demo.sh up` are enough for this
  change: its old keys for these two are deleted, as they would be good for a
  year. The commit before this one can't use it after that.
- `MODEL-0001` has a certificate for ten years, as the other devices do. In an
  existing installation it still has one for a year.
- **A device is held without a person** if it tries to publish or to listen as
  another device or as the back end, and is shut out if it goes on a minute
  later. One that registers with another's serial number is held. At most 10
  devices in an hour (`ACT_MOST`); then the new alarm `many_suspects`. Release
  it on its own page: a batch leaves it as it is. `ACT_BY_ITSELF=no` turns this
  off. Also new is the alarm `refused_subscribe`. For an existing installation,
  `./demo.sh down`, `./demo.sh images` and `./demo.sh up` are enough for this.
