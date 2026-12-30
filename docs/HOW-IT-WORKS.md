# How Housesitter works

Housesitter reads your connected systems and public security feeds on request. Muse explains the readings, and you make any changes yourself.

## The parts

```mermaid
flowchart TD
    subgraph pi["Raspberry Pi"]
        gadget["Muse gadget SDK"] <-->|"runs command and returns reply"| cli["Housesitter command line"]
        cli <-->|"passes the request and result"| runner["Runner: checks, cleans and sizes"]
        runner <-->|"calls module and receives readings"| modules["Modules: UniFi WiFi, Home Assistant, Security Watch"]
        modules <-->|"requests reads and gets data"| connection["Restricted connection"]
        credentials["Private credential files"] -->|"supplies house-system password or token"| modules
        runner -->|"saves readings and records attempts"| saved["Saved results and run history"]
        saved -->|"supplies saved versions for Security Watch"| modules
        saved -->|"supplies local data"| status["Read-only status page"]
    end
    muse["Muse (cloud)"] <-->|"requests readings and receives results"| gadget
    owner["You"] -->|"can run a command directly"| cli
    connection <-->|"signs in, reads and signs out"| unifi["UniFi Network console or server"]
    connection <-->|"reads with a token"| ha["Home Assistant"]
    connection <-->|"reads over HTTPS without credentials"| feeds["Public security feeds"]
    connection -.->|"could support later"| future["Future systems"]
    status -->|"shows readings, recent runs and settings"| browser["Your browser"]
    style future stroke-dasharray: 5 5
```

Each module can make only its listed requests. See the [Home Assistant setup](INSTALL.md#4-connect-home-assistant) for connection options.

## What happens on a collection request

| Step | Data | Checks |
| --- | --- | --- |
| 1. Ask | A command name and any inputs, such as a note or history window. | Housesitter finds the command and checks that its module is enabled. |
| 2. Check | The collection attempt and the command inputs. | Housesitter records the start before checking the inputs. Invalid requests fail before a read. |
| 3. Connect | A house system address and its credentials from a private file on the Pi, or a public feed address for Security Watch. | The connection permits only the listed requests for that system. |
| 4. Read | UniFi radio and client readings, Home Assistant current or recorded states, installed versions from either system, or public security and release feeds and the latest saved versions for Security Watch. | The module checks that the response has the expected shape. |
| 5. Select | The readings and context listed below. | The module extracts the fields it needs. Security Watch compares saved versions with published flaws and flags items for Muse to read. |
| 6. Clean and size | The reply to Muse. | The runner cleans and caps outside text, applies identifier settings and checks that the reply fits. Large replies can be shortened or split into pages. |
| 7. Save | The full cleaned result, including identifiers. | The runner saves after the answer passes its checks. Later pages can read the saved copy locally. |
| 8. Record and reply | The outcome of the run and the command reply. | Housesitter records the outcome just before returning the reply. A run interrupted before then may have only a start record. |

## Fields Muse can receive

The module specs are authoritative about field rules, sources and paging. [UniFi spec](modules/unifi_wifi.md#4-output-schema) · [Home Assistant spec](modules/home_assistant.md#4-output-schema) · [Security Watch spec](modules/security_watch.md#4-output-schema)

Paths with `[]` refer to each item in a list. **ID** fields are left out of replies when `identifiers` is set to `"none"`. **Outside text** comes from a connected system or public feed and is cleaned and length-limited. Names still appear when IDs are omitted.

### UniFi WiFi

An access point provides WiFi. A band is a range of radio frequencies. A client is a device using WiFi. dBm measures power relative to one milliwatt. Mbps means megabits per second.

#### Access points and radios

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.aps` | Access point records. | — |
| `data.aps[].id` | Access point MAC address. **ID** | — |
| `data.aps[].name` | Access point name in UniFi. **Outside text** | — |
| `data.aps[].model` | Hardware model code. | — |
| `data.aps[].firmware` | Firmware version. | — |
| `data.aps[].online` | Whether UniFi reports the access point as connected. | — |
| `data.aps[].uptime_s` | How long the access point has been running. | seconds |
| `data.aps[].client_count` | Device count reported by UniFi for the access point. | devices |
| `data.aps[].satisfaction_pct` | UniFi's experience score for the access point. | % |
| `data.aps[].uplink_type` | Whether the access point connects back by wire or wireless. | — |
| `data.aps[].uplink_speed_mbps` | Wired link speed to the switch. | Mbps |
| `data.aps[].uptime_ratio_to_peers` | Uptime divided by the median uptime of other online access points with usable readings. | ratio |
| `data.aps[].radios` | Radio records for this access point, up to 16. | — |
| `data.aps[].radios[].band` | Frequency band, such as 5 GHz. | — |
| `data.aps[].radios[].channel` | Reported channel, or the configured channel if numeric and the report is missing. | channel number |
| `data.aps[].radios[].channel_setting` | Configured channel number or a setting such as `auto`. | — |
| `data.aps[].radios[].width_mhz` | Channel width. | MHz |
| `data.aps[].radios[].tx_power_dbm` | Radio transmit power. | dBm |
| `data.aps[].radios[].tx_power_mode` | Power setting, such as `auto` or `custom`. | — |
| `data.aps[].radios[].channel_utilization_pct` | Share of airtime the radio senses as busy. | % |
| `data.aps[].radios[].self_rx_pct` | Share of all airtime this radio spends receiving. | % |
| `data.aps[].radios[].self_tx_pct` | Share of all airtime this radio spends transmitting. | % |
| `data.aps[].radios[].client_count` | Device count reported by UniFi for this radio. | devices |
| `data.aps[].radios[].satisfaction_pct` | UniFi's experience score for the radio. | % |
| `data.aps[].radios[].tx_retry_pct_cumulative` | Share of transmit attempts that were retries since the counters reset. | % |
| `data.aps[].radios[].state` | Radio status reported by UniFi. | — |
| `data.aps[].radios[].channel_reported` | Channel from the radio's report alone. | channel number |

#### Bands

`other_airtime_pct` is calculated only when there is exactly one radio on the band. For channel, width, and power, find the matching band in the radio rows above for the same access point. A median is the middle of the available readings.

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.aps[].bands` | One record per band with a radio or a client on this access point. | — |
| `data.aps[].bands[].band` | Frequency band for this record. | — |
| `data.aps[].bands[].radio_count` | Number of radios on this band. | radios |
| `data.aps[].bands[].other_airtime_pct` | Busy airtime left after subtracting the radio's own receive and transmit airtime. | % |
| `data.aps[].bands[].client_count` | Devices in the collected client records for this access point and band. | devices |
| `data.aps[].bands[].client_count_reported` | Sum of UniFi's device counts for the radios on this band, when all counts are available. | devices |
| `data.aps[].bands[].signal_clients_with_data` | Devices with a usable signal reading. | devices |
| `data.aps[].bands[].signal_median_dbm` | Median signal as the access point hears the devices. | dBm |
| `data.aps[].bands[].tx_rate_clients_with_data` | Devices with a usable access-point-to-device rate. | devices |
| `data.aps[].bands[].tx_rate_median_mbps` | Median negotiated rate from access point to device. | Mbps |
| `data.aps[].bands[].rx_rate_clients_with_data` | Devices with a usable device-to-access-point rate. | devices |
| `data.aps[].bands[].rx_rate_median_mbps` | Median negotiated rate from device to access point. | Mbps |
| `data.aps[].bands[].retry_clients_with_data` | Devices with a usable recent transmit retry reading. | devices |
| `data.aps[].bands[].tx_retry_pct_recent_median` | Median recent transmit retry percentage across devices with readings. | % |

#### Clients

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.clients` | WiFi client records. Devices reported without an access point are listed separately. | — |
| `data.clients[].id` | Device MAC address. **ID** | — |
| `data.clients[].ip` | Device IP address. **ID** | — |
| `data.clients[].name` | Device name or hostname. **Outside text** | — |
| `data.clients[].vendor` | Reported maker from the MAC prefix, or `unknown`. **Outside text** | — |
| `data.clients[].private_mac` | Whether the address is locally assigned, as with a randomized MAC. | — |
| `data.clients[].ssid` | WiFi network name. **Outside text** | — |
| `data.clients[].ap_id` | MAC address of the access point the device is using. **ID** | — |
| `data.clients[].ap_name` | Name of that access point. **Outside text** | — |
| `data.clients[].band` | Frequency band the device is using. | — |
| `data.clients[].channel` | Channel the device is using. | channel number |
| `data.clients[].wifi_standard` | WiFi standard in use, such as `ax`. | — |
| `data.clients[].wifi_standard_raw` | UniFi's original code for the WiFi standard. | — |
| `data.clients[].signal_dbm` | How strongly the access point hears the device. | dBm |
| `data.clients[].noise_dbm` | Noise level, if reported. | dBm |
| `data.clients[].tx_rate_mbps` | Negotiated rate from access point to device. | Mbps |
| `data.clients[].rx_rate_mbps` | Negotiated rate from device to access point. | Mbps |
| `data.clients[].satisfaction_pct` | UniFi's experience score for the device. | % |
| `data.clients[].tx_retry_pct_cumulative` | Share of transmit attempts retried since the device joined this access point. | % |
| `data.clients[].tx_retry_pct_recent` | UniFi's recent transmit retry figure. The exact time window is unknown. | % |
| `data.clients[].connected_s` | Time since the device joined this access point. | seconds |
| `data.clients[].idle_s` | Time since the device last sent or received traffic, as reported by UniFi. | seconds |
| `data.clients[].guest` | Whether UniFi marks the device as a guest. | — |
| `data.no_ap_clients` | Up to 10 devices reported without an access point. | — |
| `data.no_ap_clients[].id` | Device MAC address. **ID** | — |
| `data.no_ap_clients[].ip` | Device IP address. **ID** | — |
| `data.no_ap_clients[].name` | Device name or hostname. **Outside text** | — |
| `data.no_ap_clients[].vendor` | Reported maker from the MAC prefix, or `unknown`. **Outside text** | — |
| `data.no_ap_clients[].private_mac` | Whether the address is locally assigned, as with a randomized MAC. | — |
| `data.no_ap_clients[].ssid` | WiFi network name. **Outside text** | — |
| `data.no_ap_clients[].is_wired` | UniFi's wired flag. These records carry false or a missing value. | — |

#### Summary and source

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.summary` | Counts for the snapshot. | — |
| `data.summary.ap_count` | Access points in the result. | access points |
| `data.summary.ap_online_count` | Access points reported as online. | access points |
| `data.summary.client_count` | WiFi devices in the client list. | devices |
| `data.summary.no_ap_client_count` | Full count of devices reported with no access point. | devices |
| `data.summary.clients_by_band` | Device counts grouped by band. | — |
| `data.summary.clients_by_band[].band` | Frequency band for this group. | — |
| `data.summary.clients_by_band[].count` | Devices on this band. | devices |
| `data.summary.clients_by_ap` | Device counts grouped by access point. | — |
| `data.summary.clients_by_ap[].ap_id` | Access point MAC address. **ID** | — |
| `data.summary.clients_by_ap[].ap_name` | Access point name. **Outside text** | — |
| `data.summary.clients_by_ap[].count` | Devices on this access point. | devices |
| `data.summary.clients_by_ssid` | Device counts for up to 50 named networks, plus an unnamed group if present. | — |
| `data.summary.clients_by_ssid[].ssid` | WiFi network name. **Outside text** | — |
| `data.summary.clients_by_ssid[].count` | Devices in this network group. | devices |
| `source.kind` | System that supplied the readings, `unifi`. | — |
| `source.flavor` | UniFi OS or classic Network application. | — |
| `source.controller_version` | UniFi controller version. | — |
| `source.site` | Site selected in Housesitter settings. | — |

#### Installed versions

`housesitter.unifi_wifi.versions` reports the fields below and uses the
same `source` fields as a snapshot.

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.versions` | Installed UniFi software and firmware grouped by title, model and version. | — |
| `data.versions[].title` | UniFi Network, UniFi OS, or UniFi device. | — |
| `data.versions[].model` | Hardware model code, when available. | — |
| `data.versions[].version` | Installed software or firmware version, when available. | — |
| `data.versions[].count` | Items with this title, model and version. | items |
| `data.apple_signs` | Kinds of clue to Apple devices seen in the client list. | — |
| `data.apple_signs[]` | A manufacturer or device-name clue. | — |

### Home Assistant

#### Current states, summary and source

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.entities` | Current states for configured types of items, by default sensors and on/off sensors. | — |
| `data.entities[].entity_id` | Home Assistant's identifier for the item. **ID, outside text** | — |
| `data.entities[].name` | Display name for the item. **Outside text** | — |
| `data.entities[].state` | Current reading or state as Home Assistant reports it. **Outside text** | as reported |
| `data.entities[].unit` | Measurement unit supplied with the reading, if any. **Outside text** | — |
| `data.entities[].device_class` | What the item measures or represents, such as temperature. **Outside text** | — |
| `data.entities[].state_class` | How Home Assistant treats the reading, such as a measurement or running total. **Outside text** | — |
| `data.entities[].last_changed` | Time the item's state last changed. | UTC timestamp |
| `data.entities[].last_updated` | Time Home Assistant last updated the item record. | UTC timestamp |
| `data.summary` | Count for the whole snapshot. | — |
| `data.summary.entities_total` | Items kept in the snapshot. | entities |
| `source.ha_version` | Home Assistant version. **Outside text** | — |
| `source.time_zone` | Time zone configured in Home Assistant. **Outside text** | — |

#### History and summary

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.samples` | Recorded states for the requested items. | — |
| `data.samples[].entity_id` | Home Assistant's identifier for the item. **ID, outside text** | — |
| `data.samples[].at` | Time the state changed, or the record's update time if needed. | UTC timestamp |
| `data.samples[].state` | Recorded state in text. **Outside text** | unit omitted |
| `data.start_time` | Start of the requested window. | UTC timestamp |
| `data.end_time` | End of the requested window. | UTC timestamp |
| `data.summary` | Count for the whole history result. | — |
| `data.summary.samples_total` | Recorded states kept in the result. | samples |

#### Installed versions

`housesitter.home_assistant.versions` reports these fields and leaves
`source` empty.

| Field | Plain meaning | Unit |
| --- | --- | --- |
| `data.versions` | Installed software grouped by title and version. | — |
| `data.versions[].title` | Software name, such as Home Assistant Core or an app name. **Outside text** | — |
| `data.versions[].version` | Installed version as HA reports it. Core can have a null version when HA gives no usable value. **Outside text** | — |
| `data.versions[].count` | Update entities with this title and version, or 1 for Core. | items |
| `data.apple_signs` | Kinds of clue to Apple devices. | — |
| `data.apple_signs[]` | An Apple integration or a clue in an entity's ID or display name. | — |
| `data.summary` | Count for the whole versions result. | — |
| `data.summary.update_entities_not_listed` | Update entities with no usable title or installed version. | entities |

### Security Watch

`housesitter.security_watch.check` reads due feeds and saves the results.
`get` reads a saved check locally. `ack` records how Muse handled an item
in the watch's own state file.

| Field | Meaning | Unit |
| --- | --- | --- |
| `data.installed[]` | Versions used and when they were read. Version and model are **outside text**. | — |
| `data.items[]` | Flaws and releases that may apply or need review, with version comparisons and source links. Titles and links are **outside text**. | — |
| `data.wake[]` | IDs Muse should look at now. | — |
| `data.sources[]` | Feed results and when each last succeeded. | — |
| `data.problems[]` | Problems with the watch, such as stale versions or a failing feed. | — |
| `data.exploited_only[]` | Products watched only through CISA’s list of flaws known to be exploited. | — |
| `data.not_watched[]` | Named gaps in coverage. | — |

## What it cannot see

UniFi snapshots give point-in-time readings of its access points and WiFi devices. They cannot see wired clients, actual transfer speeds, how the device hears the access point, or neighbouring network names or counts. The versions command checks wired clients for Apple signs too. It gives no Apple version or update availability.

Home Assistant history covers states it recorded and still retains. It cannot show how often a sensor repeated a reading. Housesitter cannot see Home Assistant's device or room records. Home Assistant versions reports installed versions and Apple signs. It gives no Apple version or update availability.

Security Watch covers selected flaws and releases for Home Assistant, UniFi, ESPHome and Z-Wave JS. Apple, Nabu Casa, Ring and some UniFi products have coverage only for flaws known to be exploited. It misses unpublished flaws, unsafe settings and products outside its coverage. A quiet check cannot establish that your home is secure.

## What it saves on the Pi

Saved results and run records are owner-only files under `~/.local/share/housesitter/`. The default is to keep the newest 500 results per module. Each module's run history keeps the last 50 collection attempts, and connection checks have their own 50-entry history.

Saved readings can include names and identifiers. Credentials stay in separate private files and are kept out of saved results and run records.
