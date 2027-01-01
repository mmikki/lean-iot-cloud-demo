# The cloud's duties, in this demo

The client's [cloud guide](https://github.com/mmikki/lean-c-iot-client/blob/main/docs/cloud-guide.md),
section 1, lists what the cloud must do. This table says where the demo does
each, and which test shows it. Tests are in `tests/system/` unless another
place is given.

| The cloud must | Done in | Shown by |
|---|---|---|
| Authorize by the certificate's identity | [emqx.conf](../broker/emqx.conf): user name from the certificate. `broker.rules()` in [schema.sql](../db/schema.sql) | `test_access`: `a_device_cant_speak_for_another` |
| Tie the client ID to that identity | emqx.conf: `clientid_override` | `test_access`: `a_device_named_as_the_back_end_isnt_the_back_end` |
| Keep the back end's client IDs apart from the devices' | `clientid_override`, with a prefix for each listener | The same test |
| Acknowledge a registration only after storing it | [handlers.py](../demo/handlers.py): `message()` returns what to send, and the worker sends it after the commit | `test_registration_commands`: `a_resent_registration_is_stored_once_and_answered_again` |
| Handle a resent registration idempotently | `_register()`, and a unique index | The same test |
| Keep every device limited until released | `device.access`, read by `broker.rules()` | `test_access`: `a_device_cant_skip_its_release` |
| Allow the health report's topic in the limited policy before a device sends one | `broker.rules()` | `test_access`: `a_held_device_may_say_how_it_is` |
| Releasing takes more authority than configuring | Two operator rights, checked by the web part, the database and the worker | `test_api`: `each_operator_only_what_they_may`. `experiments/test_schema.py` |
| Send a device away at the broker | [requests.py](../demo/requests.py): `_block()` | `test_access`: `shut_out_and_let_in_again` |
| Acknowledge a report only after storing it | `_config()`, as for registrations | The proof of concept's scenarios, `experiments/poc.sh` |
| Judge a change by the device's state | [recon/cloud.py](../recon/cloud.py) | The same scenarios, and `test_configuration` |
| Keep to the limits the device announces | `recon/cloud.py`: `fits()`, for a domain's size | `test_configuration`: `what_the_device_cant_take_is_refused_at_once` |
| Change a domain only so often (for the client since its release 0.11.0) | `check_changes()` in schema.sql: 15 at once, and then one each 10 minutes. [What counts](data-model.md#how-much-may-be-sent-down). The web part answers 429, and says until when. A site's list isn't limited | `test_changes`: `a_domain_is_changed_only_so_often_and_is_still_switched_off`, `a_decision_is_a_change_too`. `experiments/test_schema.py`, with two at the same moment |
| Limit how many changes each user can make, to all devices together (in the client's guide since its release 0.12.0) | `next_change_by()` in schema.sql: 60 changes in 10 minutes. The alarm `operator_limit` tells the others who asked for more, also for commands, restarts and rollouts | `test_changes`: `one_operator_changes_so_many_domains_of_all_devices`. `test_sending`: `one_operator_sends_so_many_to_all_devices`. `experiments/test_schema.py` |
| Show each change that a device hasn't taken, and since when, and raise an alarm if it is connected | [changes.py](../demo/changes.py): `waits_since` on the device's page, and the alarm `change_waits` after 15 minutes. The device's own word for it is the problem `config_waits` in its health report. The page says what that means, and what to do | `test_changes`: `since_when_a_change_waits`, `a_change_that_a_connected_device_doesnt_take_is_an_alarm`, `a_device_that_takes_no_more_changes_says_so`. With the real client, `faults.py`: `too_many_changes_are_told_and_ours_arrives_by_itself` |
| Monitor for unknown or misbehaving devices | Alarms: unknown device, serial mismatch, invalid message, clone, refused publish or subscription, flapping, rejected change, no report | `test_access`, `test_untrusted` |
| Shut them out automatically | [watch.py](../demo/watch.py): one that tries to publish or to listen as another device, or as the back end, is held at once, and shut out if it goes on a minute later. One that registers with another's serial number is held. At most 10 devices in an hour; after that an alarm, as it may be a fault of ours. A person lets each go again, and no batch does. Everything else is an alarm only, also two devices with one certificate: which of them is the thief isn't known | `test_watch`. `healthy.py`: no healthy device is held, also when the database is away |
| **Notice a device whose traffic is unusual** | **Not done.** Only what the broker refuses, and what isn't valid | |
| Deauthorize rather than revoke, and end the connection | `_hold()` and `_block()`: the rules first, then the session | `test_access`: `hold_ends_the_session_and_narrows_it` |
| Give the server certificates that live for weeks, with a new key at each renewal | [renewer.py](../device/renewer.py): 30 days, renewed after 20. The broker takes it within two minutes, and no connection ends. [certificates.py](../demo/certificates.py): an alarm if less than 9 days are left. After a theft, `./demo.sh renew`; the devices accept the stolen one until it expires, as they don't check whether it is revoked | `unit/test_renewer.py`, `test_certificates`, and `renewal.py` with the real client and a board |
| **Give the devices a second CA from the start, for the day when the first one's key is stolen** | **Done for the boards.** All that connect to the cloud's broker trust two platform CAs, and nothing that runs has the second one's key. `./demo.sh switch-ca` moves the broker and the worker to it, and they trust no other from then on ([factory.py](../device/factory.py): `switch_ca()`, [renewer.py](../device/renewer.py)). Then a signed release without the first CA ends the thief's way to the boards ([maker.py](../device/maker.py): `to_trust()`), and the page counts who still trusts it (`device_ca` in [schema.sql](../db/schema.sql)). **Not done for the Linux devices, the gateway and `MODEL-0001`:** their CAs are in files, which no update here reaches. [How it goes](production.md#when-the-platform-cas-key-is-stolen) | `unit/test_factory.py`, `unit/test_renewer.py`, and `second_ca.py` with the real client, boards and the site's gateway. `unit/test_release_files.py`, `drop_ca.py`, and `false_cloud.py` with the stolen key in the broker's place |
| Hold, release or shut out in batches | [batches.py](../demo/batches.py): up to 200 devices, 5 a second unless told otherwise. A hold or a shutting out counts for all within seconds, and the pace is for their connections. The newest word on a device wins | `test_batches`, also with the real client: `the_real_client_is_held_and_comes_back_at_once`. `restart.py`: a worker that is killed in the middle |
| **Hold the whole fleet with one button** | **Not done.** 200 devices at a time, each chosen | |
| **Stop a release by itself when the released devices raise alarms** | **Not done.** A person watches, and ends the batch | |
| Refuse with a reason code | EMQX's ban list: 0x8A | `test_access`: `shut_out_and_let_in_again` |
| Expect a reply to each command, and send it again | `commands()`: the same ID until answered or expired | `test_registration_commands`: `an_unanswered_command_goes_again_with_its_id` |
| Commands only after `stored`, with an expiry | `commands()` | `test_registration_commands`: `a_held_device_gets_no_command`, `a_command_expires` |
| Maintenance for a held device, with more authority | [maintenance.py](../demo/maintenance.py): `due()`. A third operator right, checked by the web part, the database and the worker | `test_update`: `a_held_device_is_updated`. `test_api`: `each_operator_only_what_they_may` |
| Answer the registration of a version on trial | `_register()`, as any other, whatever it says of its orders | `test_orders`: `the_trial_is_answered_and_then_installed`, `what_a_device_makes_up_changes_nothing` |
| Tell a person if no registration names the order in time | `due()`: the state `no_word`, and an alarm | `test_orders`: `silence_is_an_alarm_and_a_late_word_counts` |
| Give out firmware by the piece, without a memory, from a list and never a path | `piece()`, to a device with an open order for that version only | `test_orders`: `the_pieces_are_the_file`, `only_who_was_ordered_gets_them`, `a_hostile_question` |
| Update a few devices first, then the rest | [rollout.py](../demo/rollout.py). The web part can order an update in no other way: the database refuses it | `test_orders`: `the_first_then_the_rest_a_few_at_a_time`, `one_that_goes_back_stops_it_until_somebody_decides`, `what_isnt_sent_is_taken_back`. `experiments/test_schema.py` |
| Limit how many commands and orders each user and service can send, to one device and to all of them | `check_sending()` in schema.sql: [the numbers](data-model.md#how-much-may-be-sent-down). The web part answers 429 | `test_sending`, `test_orders`: `a_device_that_had_too_many_updates_is_ordered_none`, `too_many_updates_since_a_rollout_began_stop_it`. `experiments/test_schema.py`, with many at the same moment |
| Nothing that can't be undone | No operation revokes a certificate or deletes a device. One exception, which must be confirmed: a security fix that shuts the older software out | `test_access`: `shut_out_and_let_in_again`. `test_update`: `an_update_with_no_way_back_must_be_meant` |

From the guide's later sections:

| The cloud should | Done in | Shown by |
|---|---|---|
| Hold a device whose configuration isn't what you intend, until it is | `word()` | `test_registration_commands`: `a_released_device_with_an_old_configuration_is_held_until_it_is_right` |
| Answer a device that asks whether it is still heard | `_check()` | `test_registration_commands`: `a_device_that_asks_whether_we_hear_it_is_answered` |
| Raise an alarm when a device refuses some commands as too many, and don't send those again at once | `_refuses()` in handlers.py: the alarm `commands_refused`. One that the device answered isn't sent again, and its others wait for a minute. Of an order that it refuses a device says nothing: the cloud sends it again until its time is over, and then tells a person. The health report's `commands_refused` and `orders_refused` are the alarm `problem` | `test_sending`: `a_device_that_refuses_some_is_an_alarm_and_its_others_wait`, with a device made for the test: the client's own limits come with the release after 0.9.0. `test_health`: `a_device_that_refused_some_says_so_in_its_report` |
| Treat what a device sends as untrusted | [contract.py](../demo/contract.py), and text only in [app.js](../demo/static/app.js) | `test_untrusted`, `tests/browser.py` |
| Store the health reports, and alarm on them | [health.py](../demo/health.py): three alarms only, and [what it leaves out](health.md) | `test_health`, and `faults.py` with the real client: `a_broken_sensor_is_connected_and_not_working` |
| Take a report with a field one doesn't know | `check_known()` in [contract.py](../demo/contract.py) | `test_health`: `a_newer_devices_report_is_taken` |
| Tell a person when checks stop coming | [quiet.py](../demo/quiet.py): the alarm `quiet`, after 36 hours without a check or a registration, and also when a device just isn't connected for that long. More than 10 within an hour are one alarm, as the fault is then ours or the network's. After more than an hour without the broker, the counting starts again | `test_quiet`, and `quiet.py` with the real client |
| **Count over the fleet how often devices restarted themselves** | **Not done.** The registration's `monitor` is stored with the rest of it, and nobody looks | |
| Take a device's old messages after its release, however late they come | Nothing to do: the client waits for `stored` since its release 0.8.0. An older device sends them too soon: the broker refuses them, and they are lost, usually with the alarm `refused_publish` | `old_message.py` with the real client: `its_old_messages_come_after_the_release` |
| **An alarm for traffic before registration, and for unusual rates** | **Not done.** Only what the broker refuses is an alarm. A device of release 0.8.0 or later limits its own application, and reports `publish_limit`, which is an alarm. That stops a fault, not an attacker | For the device's own limit only, `faults.py`: `a_flood_stops_in_the_device_and_is_reported` |
| **Lose no messages while the database is away** | **Not done.** The broker refuses them then: [production.md](production.md), section 3, says what follows | |

For the devices of a site, which come through its gateway ([site.md](site.md)). The duties are in the client's
[contract for a site](https://github.com/mmikki/lean-c-iot-client/blob/v0.12.0/docs/site-contract.md):

| The cloud must | Done in | Shown by |
|---|---|---|
| Let a gateway speak for its own site's devices only | [sites.py](../demo/sites.py): `speaks_for()`, by the cloud's own database | `test_sites`: `a_gateway_speaks_for_no_device_of_another_site`, `a_device_that_is_no_gateway_speaks_for_nobody` |
| Release a device: first the list, then `stored` | `word()` in [handlers.py](../demo/handlers.py), and `lets_in()` | `test_sites`: `stored_never_comes_before_the_list`, `a_state_from_before_the_hold_doesnt_count`. `site_alone.py`, with the real site |
| Hold or shut out: the cloud at once, then the list | `message()` in handlers.py, whatever the gateway does | `test_sites`: `a_held_device_is_held_whatever_its_site_does`, `one_that_is_shut_out_is_off_the_list` |
| Release many in one change of the list | `step()`: every half a second, if anything has changed | `test_sites`: `many_releases_make_few_lists` |
| Alarm when the site uses another list than ours, or says nothing for 40 minutes | `look()` | `test_sites`: `the_list_is_the_clouds_own`, `a_site_that_says_nothing_any_more` |
| **Notice at a site: which devices are connected, one that tries another's topic, two with one identity** | **Not done.** Only the site's own broker sees it, and the contract has no place for it yet: site.md, section 6 | |
| **Take the readings in batches, each once** | **Not done.** They come one by one, and late or not at all after a cut link: site.md, section 1 | |
| Show the devices at a site's door, so that somebody can approve them | `GET /sites`, and the page **Sites** | `test_site`: `one_that_isnt_on_the_list_is_mute_and_the_cloud_is_told`, `a_device_that_is_moved_here_registers_and_one_that_is_taken_away_is_mute`, `tests/browser.py` |
| **Take a technician's changes to the list** | **Not done.** They are an alarm, and the list can only be sent again | |
