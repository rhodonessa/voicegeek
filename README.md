# VoiceGeek

Temp voice channel bot for Discord. Users join a trigger channel, get their own VC, and it cleans up when everyone leaves.

## What it does

- Join a designated VC and get your own private channel
- Lock, hide, rename, limit, permit/kick/block users
- Transfer ownership or claim abandoned channels
- Mods can forcedelete or forceclaim any temp channel
- Optionally restrict creation to a specific role (e.g. Server Booster)
- Supports multiple trigger channels per server
- Orphaned channels cleaned up on restart

## Getting started

Create a bot at [discord.com/developers](https://discord.com/developers/applications) with **Message Content** and **Server Members** intents enabled.

```bash
git clone https://github.com/rhodonessa/voicegeek.git
cd voicegeek
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp enviro.env.example enviro.env
# add your bot token to enviro.env
python voicecreate.py
```

Then run `.voice setup` in Discord (requires Administrator). It walks you through picking a category, trigger VC, mod role, and optional creator role.

## Commands

**Channel owner**
- `.voice lock` / `unlock` - toggle join access
- `.voice ghost` / `unghost` - hide/show channel
- `.voice name <name>` - rename
- `.voice limit <0-99>` - user cap (0 = no limit)
- `.voice permit @user` - allow into locked channel
- `.voice kick @user` - boot someone
- `.voice reject @user` - boot and block
- `.voice unreject @user` - unblock
- `.voice transfer @user` - hand off ownership
- `.voice claim` - take over if owner left (30s grace)
- `.voice info` - show owner and member count

**Mods** (whatever role you set during setup)
- `.voice forcedelete` - nuke any temp channel you're in
- `.voice forceclaim` - take ownership of any temp channel

**Admins** (Discord Administrator permission)
- `.voice setup` - configure the bot, can run multiple times for extra triggers
- `.setlimit <0-99>` - default user limit for new channels

## Setup details

`.voice setup` asks four things:

1. Category name (creates it)
2. Trigger channel name (creates the join-to-create VC)
3. Mod role (mention or ID, gives forcedelete/forceclaim/kick immunity)
4. Creator role (optional, restricts who can make channels. type `skip` for everyone)

Config lives in a local SQLite DB, auto-created on first run.

## Deploying with systemd

```bash
sudo cp voicegeek.service /etc/systemd/system/
sudo systemctl enable --now voicegeek
```

Edit the paths in the service file to match your setup first.

## Notes

- Bot needs **Manage Channels**, **Move Members**, and **Send Messages** perms
- Only touches channels it created (tracked in DB), won't mess with your existing stuff
- Channels auto-delete when empty or after 24h
- 30s cooldown between channel deletions per user
- Category capped at 49 channels (Discord limit is 50)
- Python 3.8+, discord.py 2.0+

## License

MIT
