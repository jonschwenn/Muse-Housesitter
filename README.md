<p align="center">
  <img src="docs/images/logo.png" width="128" alt="Muse Housesitter logo">
</p>

<h1 align="center">Muse Housesitter</h1>

<p align="center"><strong>Ask Muse about your WiFi and home sensors.</strong></p>

“Why does my laptop struggle on WiFi upstairs?” “How cold did the greenhouse
get last night?”

Housesitter lets Muse check your **UniFi WiFi** and **Home Assistant** readings
from a Raspberry Pi. You ask a question, Housesitter gathers the readings,
and Muse explains what they suggest. You decide what to change.

[Install on your Pi](docs/INSTALL.md) · [Try a question](#ask-muse) · [Explore the docs](#technical-reference)

## Get started

You'll need a Raspberry Pi paired with Muse through the
[Linux gadget SDK](docs/INSTALL.md#1-before-you-start) and at least one of
the two systems below. Housesitter is still early in development.

1. [Install Housesitter](docs/INSTALL.md#2-install) on your Pi.
2. Connect [UniFi](docs/INSTALL.md#3-connect-unifi), [Home Assistant](docs/INSTALL.md#4-connect-home-assistant), or both.
3. Run [`housesitter config-check` and `housesitter doctor --check`](docs/INSTALL.md#5-check-the-connection) on the Pi.
4. [Ask Muse for a first reading](docs/INSTALL.md#6-try-it-in-muse).

After installation, you can ask Muse to walk you through connecting and
checking your systems.

## Ask Muse

<img align="right" src="docs/images/mascot.png" width="108" alt="Housesitter mascot">

**“Which access point is my laptop using upstairs?”**

> Your laptop is still connected to the downstairs access point, and its
> signal is weak. Try reconnecting to WiFi upstairs, then ask me to check again.

*Example reply from Muse using invented readings.*

**“Did moving the access point help?”** Ask Muse to take a UniFi snapshot
before you move it. Once it's back online, check again with your laptop in
the same spot. Muse can compare signal strength and how busy the WiFi
channel was during each check.

**“How cold did the greenhouse get last night?”** Muse can look through
the temperature readings Home Assistant recorded, pick out the lowest
reading and tell you when it happened.

**“Which sensors are unavailable?”** Muse can check which sensors Home
Assistant currently lists as unavailable and when their states last changed.

## Security alerts

<img align="right" src="docs/images/detective.png" width="128" alt="Housesitter mascot with a magnifying glass">

**“Does that critical update affect me?”** [Security Watch](docs/INSTALL.md#turn-on-security-watch-optional)
compares your saved UniFi and Home Assistant versions with public security
advisories. It’s off by default. Muse can set up a schedule with your approval.

A **CVE ID** identifies a published vulnerability. When available, a [CVSS score](https://www.first.org/cvss/v4.0/specification-document)
rates its severity from 0 to 10. **High** means 7.0–8.9 and **Critical**
means 9.0–10.0. Muse also considers whether attackers are already
exploiting the flaw and whether your version has the fix.

If you need to act, Muse tells you what’s affected, how soon to
update and which version contains the fix, if available. You get
a link to the advisory, too. Lower-severity fixes can wait for your next
routine update. Already patched? No alert. You install updates yourself.
The watch covers selected published flaws, so a quiet check can’t tell you
your home is secure.

## What gets shared

Housesitter collects readings only when you or Muse ask. Its commands can't
change WiFi settings or control devices. Treat your Home Assistant token
as capable of both reading and controlling devices.

Housesitter keeps credentials out of replies, logs and saved readings.
**Readings sent to Muse leave the Pi.** You can [omit identifiers](docs/ARCHITECTURE.md#7-identifiers-and-privacy)
from replies. Names still appear, and saved readings retain identifiers.

The [optional status page](docs/INSTALL.md#7-open-the-status-page-optional)
lets you inspect saved readings and past runs without collecting new data.

## Technical reference

Start with the [system diagram](docs/HOW-IT-WORKS.md#the-parts), [follow a request](docs/HOW-IT-WORKS.md#what-happens-on-a-collection-request)
or [look up a field and its units](docs/HOW-IT-WORKS.md#fields-muse-can-receive).

| Integration | What Muse can ask for | What comes back | What Housesitter reads |
| --- | --- | --- | --- |
| **UniFi WiFi** | [Commands](docs/modules/unifi_wifi.md#3-commands) · [Versions](docs/modules/unifi_wifi.md#8-versions-command) | [Output schema](docs/modules/unifi_wifi.md#4-output-schema) | [API endpoints](docs/modules/unifi_wifi.md#2-upstream) |
| **Home Assistant** | [Commands](docs/modules/home_assistant.md#3-commands) · [Versions](docs/modules/home_assistant.md#9-versions-command) | [Output schema](docs/modules/home_assistant.md#4-output-schema) | [API endpoints](docs/modules/home_assistant.md#2-upstream) |
| **Security Watch** | [Commands](docs/modules/security_watch.md#3-commands) | [Output schema](docs/modules/security_watch.md#4-output-schema) | [Public feeds](docs/modules/security_watch.md#2-upstream) |

**For contributors** · [Architecture](docs/ARCHITECTURE.md) · [Writing a module](docs/MODULES.md)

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
