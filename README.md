# Muse Housesitter

Have you ever wanted to give Claude, or really any good LLM, the ability to help you configure complex systems you run that may be working, but far from optimal? The stupid thing would be to give an LLM Agent direct access to your Unifi or Home Assistant portal. Instead the better approach is to write scripts to gather data to analyze which the LLM Agent can use to make recommendations or help with config examples.

Along comes Muse, which is a helpful little agent running somewhere constantly on a VM. It's pretty useful if you trust Meta and connect it to things. I wouldn't say I trust it completely, but it has a really interesting functionality of 'Gadgets'. You can load the Gadgets SDK on a Raspberry Pi for example and Muse will be able to control the Pi. For example, it could write and run scripts, access things within your home network, etc.

I have a Pi on my IoT VLAN and I use it to look at radio/WiFi stats using a read-only Unifi user. I plan on extending this to other things and will be adding modules over time.

Regardless of your feelings on AI, please understand that this is a human-run project using tools for code testing and release velocity. Low-quality submissions will not be accepted.

---

## What it does

When Muse asks for readings, Housesitter runs on your Raspberry Pi and reads
from UniFi or Home Assistant. Muse explains what the readings show, and you
decide what to change. Housesitter never changes anything in your house.

## What you can ask Muse

- Which devices have a weak WiFi signal right now?
- Which WiFi channels are busiest at my access points?
- Which UniFi software and firmware versions are installed?
- Which access points are offline, and which have short uptimes that might
  point to a recent restart?
- What do my Home Assistant sensors read right now?
- Which sensors does Home Assistant report as unavailable?
- Which versions of Home Assistant and its apps are installed?
- How did my temperature sensor's recorded readings change over the last day?

## How it fits together

```mermaid
flowchart TD
    muse["Muse (cloud)"]
    unifi["UniFi console"]
    ha["Home Assistant"]
    browser["Your browser"]
    future["Future systems"]

    subgraph pi["Raspberry Pi"]
        gadget["Muse gadget SDK"]
        cli["Housesitter command line"]
        runner["Runner"]
        modules["Modules: unifi_wifi or home_assistant"]
        connection["Restricted connection"]
        saved["Saved results and run history"]
        status["Read-only status page"]

        gadget -->|"runs command"| cli
        cli -->|"passes request"| runner
        runner -->|"calls selected module"| modules
        modules -->|"requests permitted reads"| connection
        runner -->|"saves readings and records runs"| saved
        saved -->|"supplies local data"| status
    end

    muse <-->|"asks for readings and gets results"| gadget
    connection -->|"signs in and reads"| unifi
    connection -->|"reads with token"| ha
    connection -.->|"could support later"| future
    status -->|"shows saved data"| browser
    style future stroke-dasharray: 5 5
```

| Part | What it does |
| --- | --- |
| Muse and the gadget SDK | Muse asks for readings. The SDK runs the command on the Pi and brings the answer back. |
| Housesitter command line and runner | Accept the request, check it, clean the answer and fit it to size. |
| Modules | Each knows which readings to collect from one system. |
| Restricted connection | Uses the password or token stored on the Pi. Each module has a fixed list of permitted reads. UniFi can also sign in and out. |
| Saved results and run history | Hold readings and a record of collection attempts on the Pi. |
| Status page | Shows saved readings, run history and settings without secrets in your browser. |

## What happens when Muse asks

1. Muse asks the gadget SDK to run a Housesitter command on the Pi.
2. Housesitter notes the collection attempt and checks the request.
3. It connects to the chosen system using the saved password or token.
4. The module reads current data, installed versions or recorded Home Assistant states.
5. The module picks out the readings and context listed below.
6. The runner cleans outside text and fits the reply, using pages when needed.
7. The runner saves the full cleaned result on the Pi.
8. Housesitter records the outcome and sends the reply back through the SDK.

## What data Muse gets

### UniFi WiFi

| Group | What it contains |
| --- | --- |
| Access point | Name, model, firmware, online status, uptime (seconds) and wired link speed (Mbps). |
| Radio | Frequency band, channel, channel width (MHz), transmit power (dBm), channel use (%) and transmit retries (%). |
| Band | The access point's radio and client counts for each band, with middle values for client signal (dBm), link rates (Mbps) and recent retries (%) when reported. |
| Client | Device and network names, access point, signal and noise (dBm), negotiated link rates (Mbps), retries (%) and time connected (seconds). |
| Summary | Counts of access points and devices, with device counts by band, access point and network name. |
| Installed versions | Network application, UniFi OS, and device firmware versions, with counts by model and version. The `housesitter.unifi_wifi.versions` command also reports signs of Apple devices. |

### Home Assistant

| Group | What it contains |
| --- | --- |
| Entity | A sensor or other item Home Assistant tracks. Includes its name, current state, unit if reported, and when the state changed or was updated (UTC). |
| History sample | One recorded state and its time (UTC) for a requested entity. History samples carry no unit. |
| Installed versions | HA Core and versions reported by update entities, such as Supervisor, OS and apps. The `housesitter.home_assistant.versions` command also reports signs of Apple devices. |
| Summary | Number of entities in a snapshot, samples in a history result, or update entities left out of a versions result. History also includes the requested start and end times (UTC). |

MAC addresses identify UniFi devices, IP addresses show their network
addresses, and entity IDs identify items in Home Assistant. Set
`identifiers: "none"` in the Housesitter settings to leave these fields out
of replies. Device, network and entity names stay in replies, and saved
results on the Pi still contain identifiers.

See [How it works](docs/HOW-IT-WORKS.md) for every field and what it means.

## Get started

You need a Raspberry Pi paired with Muse, the updated Linux gadget SDK, Python 3.9+ with venv, git, internet access and an account with sudo.

1. [Install Housesitter on the Pi](docs/INSTALL.md#2-install).
2. [Connect UniFi](docs/INSTALL.md#3-connect-unifi) if you use it.
3. [Connect Home Assistant](docs/INSTALL.md#4-connect-home-assistant) if you use it.
4. Run [`housesitter doctor --check`](docs/INSTALL.md#5-check-the-connection) on the Pi, then [try a question in Muse](docs/INSTALL.md#6-try-it-in-muse).

After installation, you can ask Muse to walk you through connecting and checking your systems.

Housesitter is still early in development.

## Principles

- **Collect on request.** Muse or you choose when to take a reading. Housesitter has no collection schedule.
- **Keep credentials on the Pi.** Passwords and tokens live in files only the owner can read. Housesitter uses them to connect and keeps them out of replies, logs and saved readings.

## Contributing

Read [`AGENTS.md`](AGENTS.md) first. It holds the rules for testing,
review gates, and documentation, and it applies to people and agents alike.

## License

MIT. See [`LICENSE`](LICENSE).

## Independence, privacy, and support

**An independent, unofficial personal project by Jon Schwenn.** Muse
Housesitter is not affiliated with, sponsored by, endorsed by, or maintained
by Meta Platforms, Inc. or its affiliates. See
[attribution and independence](ATTRIBUTION.md) for upstream credits and
third-party names.

Housesitter runs locally, but **results returned to Muse through the SDK
leave the Pi for Muse's service**. Module results can include device names,
network names, MACs, and IPs. Read-only access limits changes to the systems
Housesitter observes; it does not make the integration offline or control
what Muse can do through the SDK's other commands. Review the
[Gadget SDK Token Terms](https://gadgets.muse.ai/sdk-terms),
[Muse terms](https://muse.ai/terms), and
[Muse privacy policy](https://muse.ai/privacy) before connecting your network.

Report Housesitter bugs and documentation or attribution concerns through
[this repository's issues](https://github.com/jonschwenn/Muse-Housesitter/issues).
Use invented examples: never post credentials or real house data. Meta and
Ubiquiti do not provide support for this project. See
[ATTRIBUTION.md](ATTRIBUTION.md) for upstream credits and the separate
software licenses and service terms.

For announcements, demos, and responses to affiliation questions, see the
[public communication guide](docs/COMMUNICATIONS.md).
