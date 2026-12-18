# Release keys: signing your own Moonstem updates

Moonstem can update itself, but it only installs a version **you** signed with a release key that stays on your
own computer. Until you pin a key, a computer only checks for updates (Studio shows an Update button).
Why it works this way: `docs/LEARN.md` (Phase 17 and v0.1.19).

Run these in a normal terminal window (on Windows, PowerShell from the Start menu), inside your Moonstem folder.
The release command asks for your key's passphrase, so it needs a real terminal, not an embedded one.

You need your **own fork or copy** of Moonstem to release from, and you release in the same repo your computers
update from (the tag must point at a commit they download). A computer trusts only the keys pinned on it, so
nobody else's key (including the author's) is ever trusted by your computers.

## 1. Make your release key (once)

```
python -m moonstem release keygen
```
Give it a passphrase. It saves `~/.ssh/moonstem_release` (the private half: never copy or share it) and
`~/.ssh/moonstem_release.pub` (the public line `ssh-ed25519 AAAA... moonstem-release`: safe to share), pins it on
this computer and prints its fingerprint (`SHA256:...`).

## 2. Pin the key on each of your computers (once per computer)

```
python -m moonstem update trust add "ssh-ed25519 AAAA... moonstem-release"
```
Check that the fingerprint it prints is the one from step 1. On a Linux server, also install the daily timer:
copy `deploy/cocoon/moonstem-update.service` and `.timer` to `~/.config/systemd/user/`, then
`systemctl --user daemon-reload && systemctl --user enable --now moonstem-update.timer`.

## 3. Make a release (every new version)

1. Bump the version in `moonstem/__init__.py` and `pyproject.toml`, merge to `main`, then on the computer with the key:
   ```
   git pull
   python -m moonstem release
   ```
2. Read the list of commits it will vouch for, type the version (like `v0.1.20`), then your passphrase.
3. It ends with `✓ signed ... and pushed it`. Your computers install it by themselves within a day.

## 4. Check a computer

```
python -m moonstem update status
python -m moonstem update trust list
```
Good: `mode: signed` and `up to date (v...)`. `refused ...` lines say why a version wasn't installed.

## 5. Give a key an end date (or take it away)

```
python -m moonstem update trust expire SHA256:<fingerprint> 2030-01-31
python -m moonstem update trust expire SHA256:<fingerprint> never
```
Run it on every computer (v0.1.19 or newer). After the end of that day (UTC), releases signed with that key are
refused. The date is checked against online clocks (the HTTPS time of github.com, cloudflare.com and google.com),
never the computer's own clock alone, which can be set back. With no internet, that key's releases wait.
Useful when you'll stop using a computer that holds a key, such as one you'll give back or sell.

## 6. Move signing to another computer (rotation)

1. On the new computer: `python -m moonstem release keygen`.
2. Pin its public line on every computer (section 2).
3. Sign the next release from the new computer (section 3).
4. Retire the old key: an end date (section 5) or `trust remove` (section 7).

Never copy a private key to another computer: make a fresh one.

## 7. A computer with a key is lost or stolen

Straight away, on every other computer:
```
python -m moonstem update trust remove SHA256:<its fingerprint>
```
An end date isn't enough here: it only starts counting on its day. If it was your only key, do section 6.

## 8. Before giving a computer away

Make sure a release signed elsewhere has installed everywhere, remove its key everywhere (section 7), then on that
computer delete `~/.ssh/moonstem_release` and its `.pub`, log out of GitHub (`gh auth logout`), remove its other
SSH keys from GitHub and your servers, and delete `~/.moonstem`.

## Troubleshooting

| What you see | What to do |
|---|---|
| The passphrase prompt ignores Enter | You're in an embedded terminal: use a normal terminal window. |
| `usage: ...` | A typo or extra text after the command, or that computer runs an older version (`update run` first). |
| `signing failed (wrong passphrase?)` | Wrong passphrase, or the key file's permissions changed. |
| `refused vX: ... no online clock answered` | No internet, or the clock sites are blocked. It retries on the next run. |
| `refused vX: ... expired after ...` | Signed with an expired key: sign it again with a current key. |
| `not newer than the last release` | Bump the version first. |
