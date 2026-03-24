import os
import discord
from discord.ext import commands
import logging
import sys

BOT_NAME = "voicegeek"
ENV_PATH = f"/etc/bots/{BOT_NAME}/enviro.env"

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(name)s: %(message)s',
    stream=sys.stdout
)
log = logging.getLogger("voicegeek")

def load_env(path):
    env = {}
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    env[key.strip()] = val.strip()
    return env

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix=".", intents=intents)
bot.remove_command("help")

async def _setup_hook():
    try:
        await bot.load_extension('cogs.voice')
        log.info("Loaded cogs.voice")
    except Exception as e:
        log.error(f"Failed to load cogs.voice: {e}", exc_info=True)

bot.setup_hook = _setup_hook

@bot.event
async def on_ready():
    log.info(f"Logged in as {bot.user.name} ({bot.user.id})")

if __name__ == "__main__":
    env = load_env(ENV_PATH)
    token = env.get("BOT_TOKEN")
    if not token:
        log.error(f"BOT_TOKEN not found in {ENV_PATH}")
        exit(1)

    bot.run(token)
