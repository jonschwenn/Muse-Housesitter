# Install Housesitter on a Raspberry Pi

## 1. Before you start

- Start with a Pi paired with Muse through the Linux gadget SDK, updated
  after 2026-10-29. If needed, run the [SDK installer][sdk] again.
- Have Python 3.9+ with venv, git, internet access, and an account with sudo.
- Connect UniFi, Home Assistant, or both. Skip any system you don't use.

## 2. Install

Run this from your own account on the Pi. Sudo may ask for your password.

```sh
git clone https://github.com/jonschwenn/Muse-Housesitter.git ~/Muse-Housesitter &&
bash ~/Muse-Housesitter/install/install.sh install --run-as "$(whoami)" --with-dashboard --restart-musegadget
```

The installer restarts `musegadget`, which stops any command Muse is running.
Add `--dry-run` to the install command to preview it.
Set `NO_COLOR=1` to turn off the installer's terminal art.

If you installed the SDK with a different `--run-as` account, replace
`"$(whoami)"` with that account's name and do steps 3–5 in a shell opened
with `sudo -u NAME -H bash`, using the same name in place of `NAME`.

Muse runs as the SDK's account, so it could read saved credentials and
change a checkout it owns. Use a View Only UniFi account and type sudo
commands yourself. Muse can edit config and run checks. Enter secrets only
at the hidden prompts on the Pi. Keep them out of config and chats with Muse.

After step 2, you can ask Muse to walk you through steps 3–5. Enter secrets only on the Pi.

## 3. Connect UniFi

In **Admins & Users** on your UniFi console, create a dedicated local
**View Only** account for Network and your site, with remote access and SSO off.
Enter the password at the hidden prompt in Bash. The installer created
the secrets directory.

```sh
(set +x; umask 077; IFS= read -rsp 'UniFi password: ' v && echo &&
  printf '%s' "$v" > ~/.config/housesitter/secrets/unifi_password &&
  chmod 600 ~/.config/housesitter/secrets/unifi_password)
```

```sh
nano ~/.config/housesitter/config.json
```

Under `modules.unifi_wifi`, leave `enabled` set to `true` and set:

- `base_url` to your console's HTTPS address with no path. Use the
  port if it differs from 443, for example `https://192.0.2.1:8443`.
- `site` to the site's API identifier, usually `default`.
- `flavor` to `unifi_os` for a UniFi OS console or `classic` for
  a self-hosted Network application.
- `auth.username` to the View Only account's username.
  Leave `auth.password_secret` set to `unifi_password`.

UniFi consoles usually use a self-signed certificate. Before the
first check, remove the example config's fake pin by setting `"tls": {}`.
A trusted certificate needs no pin.

### Check HTTPS and save a certificate

Muse can check HTTPS and save the certificate fingerprint with your
approval. For manual setup, run `housesitter doctor --check`.

If the module reports `upstream_tls`, look in `data.modules[].tls[]`. A
null `fingerprint_sha256` means doctor found no working HTTPS on that
port. Check the HTTPS address and port, then rerun doctor. The fingerprint
field is omitted when `housesitter.identifiers` is set to `"none"`.

For a self-signed certificate, you can compare the reported fingerprint
with the SHA-256 fingerprint in your browser's certificate viewer or on
the system itself. If they differ, leave the config alone. If the
certificate changed, confirm that you renewed or replaced it before
updating an existing pin.

Save the reported fingerprint in the module's `tls.fingerprint_sha256`.
Saving it trusts whatever answered at that address, which can then
receive the credential. Rerun doctor and check that `pin_matches` is true.

## 4. Connect Home Assistant

Open Home Assistant in your browser and copy the address you use at home.
Keep the scheme (`http://` or `https://`), host and any port. Drop the
path. Home Assistant defaults to plain HTTP, for example
`http://192.0.2.10:8123`. Anyone who captures HTTP traffic between the Pi
and Home Assistant can read the token and act as its user, including
controlling devices, until you revoke the token.

In **Settings → People → Users**, add a dedicated user with
**Administrator** off. Sign in as that user, open **Security** in its
profile, and create a **Long-lived access token**. A non-admin user can
still control devices, so keep the token private. Housesitter only sends reads.

Enter the token at this hidden prompt in Bash on the Pi.

```sh
(set +x; umask 077; IFS= read -rsp 'Home Assistant token: ' v && echo &&
  printf '%s' "$v" > ~/.config/housesitter/secrets/ha_token &&
  chmod 600 ~/.config/housesitter/secrets/ha_token)
```

The example config includes a disabled `home_assistant` section. If yours
is missing it, copy the section from `install/config.example.json` into
`modules`. Set `modules.home_assistant.enabled` to `true` and
`base_url` in that section to the address you copied. Leave
`token_secret` set to `ha_token`. If you're skipping UniFi, set
`modules.unifi_wifi.enabled` to `false`.

Leave `"tls": {}` for HTTP or for HTTPS with a trusted certificate. If
you choose HTTP, remove `allow_http` if it is in your config. For HTTPS
with a self-signed certificate, follow
[Check HTTPS and save a certificate](#check-https-and-save-a-certificate)
using the Home Assistant section of the config.

## 5. Check the connection

```sh
housesitter config-check
housesitter doctor --check
```

`config-check` should print `config ok:` and show each module you set up as
`enabled`. In the doctor report, each enabled module should show `"problem": null`.
Over HTTP, the Home Assistant check also ends with a plain HTTP warning.
That is expected.

- **UniFi:** Look for `account role: View Only (verified from the API)`.
  If doctor says the role is unverified, confirm it in **Admins & Users**.
- **Home Assistant:** Look for `Home Assistant answered and accepted the token`.
  An administrator finding means you can reduce access by turning off
  **Administrator** for the dedicated user or replacing a token made
  under a different user. A verified non-admin token can still control
  devices. If access is unverified, confirm in **Settings → People → Users**
  that **Administrator** is off for the user who made the token.

If Muse is walking you through setup and doctor finds a broader role,
Muse explains the risk and offers the fix. If you want to keep that
access, you can type **I UNDERSTAND** to continue.

Config and secret changes need no Muse restart. If you opened a separate
shell in step 2, type `exit` now.

## 6. Try it in Muse

Ask Muse to take a UniFi snapshot with `housesitter.unifi_wifi.snapshot`
or a Home Assistant snapshot with `housesitter.home_assistant.snapshot`.

### Turn on Security Watch (optional)

Once your connections work, ask Muse to run and save the `versions`
command for each connected system. In the same config file, add or update
this entry under `modules`:

```json
"security_watch": { "enabled": true, "stale_after_hours": 48 }
```

Security Watch is off by default. It reads public feeds over HTTPS and
compares flaws with saved versions where it can. It also flags known
exploited flaws and newer stable Home Assistant releases for Muse to read. Feed operators see your public
IP address and which feeds you read. Feed requests carry no installed versions
or local addresses.

In the `security_watch` entry, the optional `also_watch` object has five
switches. `apple`, `nabu_casa` and `ring` default to true. Each watches
that vendor through CISA's list of flaws known to be exploited.
`esphome` and `zwave_js` default to false. Each watches advisories and
releases that mention security. They turn on by themselves when Home
Assistant reports the product. Set either to true to watch it even if
Home Assistant doesn't report it.

Ask Muse to run `housesitter.security_watch.check` and propose a schedule.
The suggested schedule checks feeds every 30 minutes and reads each
connected system's versions each morning. Muse sets it up after you
approve it. Housesitter installs no schedule.

When the watch is enabled, `housesitter doctor --check` reports if it has
never run or its last check was over two hours ago. See [what the watch covers](modules/security_watch.md#1-purpose).

## 7. Open the status page (optional)

```sh
sudo systemctl enable --now housesitter-serve
```

Open `http://127.0.0.1:8080/` in a browser on the Pi. To open the page on
your local network, edit `dashboard` inside `housesitter` in the config.
Use the Pi's LAN address in place of the example address.

```json
"dashboard": {
  "bind": "192.0.2.20",
  "port": 8080,
  "allowed_hosts": ["192.0.2.20"]
}
```

Run `sudo systemctl restart housesitter-serve` from your own account,
then open the Pi's LAN address on port 8080 using HTTP. The page has no
login. Anyone who can reach the port can see device names, MACs, and IPs.

## 8. Upgrade

Run this yourself on the Pi. Your settings and saved data are kept.

```sh
cd ~/Muse-Housesitter && git pull --ff-only && bash install/install.sh upgrade --restart-musegadget
```

The upgrade restarts the status page service if it is running or waiting
for an automatic restart, and leaves an owner-stopped service stopped.
After restarting, the installer checks once a second for up to 20 checks
and says so in the summary if it never sees five active checks in a row.

If you want to connect Home Assistant over HTTP after upgrading, give Muse
the HTTP address you use at home. Muse updates the settings and checks
the connection. See [Connect Home Assistant](#4-connect-home-assistant)
to update the config yourself.

The upgrade installs three Security Watch command files, for `check`,
`get`, and `ack`. It keeps your existing config. To turn on the watch,
add the missing section using the [optional setup](#turn-on-security-watch-optional).

## 9. Uninstall

Run this yourself on the Pi to remove Housesitter and its Muse commands.

```sh
bash ~/Muse-Housesitter/install/install.sh uninstall --restart-musegadget
```

To also delete settings, secrets, and saved data, replace `NAME` with the
SDK's run-as account in this command and confirm the purge when prompted.

```sh
bash ~/Muse-Housesitter/install/install.sh uninstall --purge --run-as NAME --restart-musegadget
```

Delete the UniFi account and revoke the Home Assistant token you created.

## 10. Troubleshooting

| What you see | What to check |
| --- | --- |
| Home Assistant · `config_invalid` with "only allows HTTPS" | The config has `allow_http: false`. Use an HTTPS address, or remove `allow_http` if you choose HTTP. |
| `config_invalid` | Check the named config field, JSON syntax, and address. For UniFi, check the flavor. |
| `secret_unreadable` | Check the file path, run-as ownership, and mode 600. Use `ls -l` to check permissions. |
| `upstream_tls` | [Check HTTPS and save a certificate](#check-https-and-save-a-certificate). A null fingerprint points to an HTTPS address or port problem. For a changed pin, confirm the certificate was replaced. |
| `upstream_auth` | Check the UniFi username, password, and account access, or the Home Assistant token. |
| `timeout` | Check that the Pi can reach the system on the configured port. |
| Muse can't see the commands | Run `sudo journalctl -u musegadget \| grep commands`. Look for `housesitter.describe`. If the SDK is too old, update it. |
| `housesitter-serve: restarted, but not staying up` | The upgrade completes. Run `sudo journalctl -u housesitter-serve -n 20` and look for startup errors, such as a config that names an unknown module. |
| Install failed partway | Fix the reported error, run `bash ~/Muse-Housesitter/install/install.sh uninstall`, then repeat the install command in step 2. |

[sdk]: https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux
