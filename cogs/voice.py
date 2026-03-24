import discord
import asyncio
import time
from discord.ext import commands
import sqlite3
import logging

log = logging.getLogger("voicegeek")

DB_PATH = '/etc/bots/voicegeek/voice.db'


def get_db():
    return sqlite3.connect(DB_PATH)


def init_db():
    conn = get_db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS guild (
        guildID INTEGER, ownerID INTEGER, voiceChannelID INTEGER,
        voiceCategoryID INTEGER, modRoleID INTEGER DEFAULT 0,
        creatorRoleID INTEGER DEFAULT 0
    )""")
    c.execute("CREATE TABLE IF NOT EXISTS voiceChannel (userID INTEGER, voiceID INTEGER)")
    c.execute("CREATE TABLE IF NOT EXISTS userSettings (userID INTEGER, channelName TEXT, channelLimit INTEGER)")
    c.execute("CREATE TABLE IF NOT EXISTS guildSettings (guildID INTEGER, channelName TEXT, channelLimit INTEGER)")
    conn.commit()
    conn.close()


class Voice(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._cleanup_done = False
        self._deletion_cooldowns = {}
        self._owner_left_at = {}
        init_db()

    def is_mod(self, member):
        if member.guild_permissions.administrator:
            return True
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT modRoleID FROM guild WHERE guildID = ?", (member.guild.id,))
            rows = c.fetchall()
            mod_role_ids = {row[0] for row in rows if row[0]}
            return any(role.id in mod_role_ids for role in member.roles)
        finally:
            conn.close()

    def _get_user_channel(self, c, user_id):
        c.execute("SELECT voiceID FROM voiceChannel WHERE userID = ?", (user_id,))
        row = c.fetchone()
        if row is None:
            return None
        channel = self.bot.get_channel(row[0])
        if channel is None:
            log.warning(f"Channel {row[0]} in DB but not in cache for user {user_id}")
        return channel

    def _get_channel_owner(self, c, channel_id):
        c.execute("SELECT userID FROM voiceChannel WHERE voiceID = ?", (channel_id,))
        row = c.fetchone()
        return row[0] if row else None

    @commands.Cog.listener()
    async def on_ready(self):
        if self._cleanup_done:
            return
        self._cleanup_done = True

        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT userID, voiceID FROM voiceChannel")
        rows = c.fetchall()
        cleaned = 0
        resumed = 0
        for user_id, voice_id in rows:
            channel = self.bot.get_channel(voice_id)
            if channel is None or len(channel.members) == 0:
                if channel is not None:
                    try:
                        await channel.delete()
                    except Exception as e:
                        log.warning(f"Failed to delete orphan channel {voice_id}: {e}")
                c.execute("DELETE FROM voiceChannel WHERE voiceID = ?", (voice_id,))
                cleaned += 1
            else:
                asyncio.create_task(self._monitor_channel(channel, user_id))
                resumed += 1
        conn.commit()
        conn.close()
        log.info(f"Startup cleanup: {cleaned} orphans removed, {resumed} channels resumed")

    async def _monitor_channel(self, channel, user_id):
        try:
            if len(channel.members) > 0:
                def check(member, before, after):
                    return len(channel.members) == 0
                await self.bot.wait_for('voice_state_update', check=check, timeout=86400)
        except asyncio.TimeoutError:
            log.info(f"Channel {channel.id} hit 24h timeout, cleaning up")

        self._deletion_cooldowns[user_id] = time.time()
        self._owner_left_at.pop(channel.id, None)

        try:
            await channel.delete()
        except discord.NotFound:
            pass
        except Exception as e:
            log.warning(f"Failed to delete channel {channel.id}: {e}")

        conn = get_db()
        try:
            conn.execute("DELETE FROM voiceChannel WHERE voiceID = ?", (channel.id,))
            conn.commit()
        finally:
            conn.close()

    # --- Core: join-to-create listener ---

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if before.channel != after.channel:
            conn_tmp = get_db()
            try:
                c_tmp = conn_tmp.cursor()
                if before.channel is not None:
                    owner_id = self._get_channel_owner(c_tmp, before.channel.id)
                    if owner_id == member.id:
                        self._owner_left_at[before.channel.id] = time.time()
                if after.channel is not None:
                    owner_id = self._get_channel_owner(c_tmp, after.channel.id)
                    if owner_id == member.id:
                        self._owner_left_at.pop(after.channel.id, None)
            finally:
                conn_tmp.close()

        if after.channel is None:
            return
        if before.channel == after.channel:
            return

        conn = get_db()
        try:
            c = conn.cursor()
            guild_id = member.guild.id

            c.execute("SELECT voiceChannelID, voiceCategoryID, modRoleID, creatorRoleID FROM guild WHERE guildID = ?", (guild_id,))
            guild_rows = c.fetchall()
            if not guild_rows:
                return

            # Find matching trigger channel
            matched_row = None
            for row in guild_rows:
                if after.channel.id == row[0]:
                    matched_row = row
                    break
            if matched_row is None:
                return

            category_id = matched_row[1]
            mod_role_id = matched_row[2]
            creator_role_id = matched_row[3]

            # Access check: mods and admins always allowed
            if not self.is_mod(member):
                has_access = False
                if creator_role_id:
                    member_role_ids = {r.id for r in member.roles}
                    has_access = creator_role_id in member_role_ids
                else:
                    # No creator role set, anyone can create
                    has_access = True

                if not has_access:
                    try:
                        await member.send("You don't have the required role to create a voice channel.")
                    except discord.Forbidden:
                        pass
                    try:
                        await member.move_to(None)
                    except Exception:
                        pass
                    return

            # 30s deletion cooldown
            last_deleted = self._deletion_cooldowns.get(member.id)
            if last_deleted and (time.time() - last_deleted) < 30:
                remaining = int(30 - (time.time() - last_deleted))
                try:
                    await member.send(f"Please wait {remaining}s before creating another channel.")
                except discord.Forbidden:
                    pass
                try:
                    await member.move_to(None)
                except Exception:
                    pass
                return

            # Already owns a channel
            c.execute("SELECT voiceID FROM voiceChannel WHERE userID = ?", (member.id,))
            if c.fetchone() is not None:
                try:
                    await member.send("You already have a channel! You've been put on a 15 second cooldown.")
                except discord.Forbidden:
                    pass
                await asyncio.sleep(15)
                c.execute("SELECT voiceID FROM voiceChannel WHERE userID = ?", (member.id,))
                if c.fetchone() is not None:
                    return

            # Channel name and limit
            c.execute("SELECT channelName, channelLimit FROM userSettings WHERE userID = ?", (member.id,))
            setting = c.fetchone()
            c.execute("SELECT channelLimit FROM guildSettings WHERE guildID = ?", (guild_id,))
            guild_setting = c.fetchone()

            if setting is None:
                name = f"{member.name}'s channel"
                limit = guild_setting[0] if guild_setting else 0
            else:
                name = setting[0]
                if setting[1] == 0 and guild_setting:
                    limit = guild_setting[0]
                else:
                    limit = setting[1]

            # Category overflow check
            category = self.bot.get_channel(category_id)
            if category is None:
                log.error(f"Category {category_id} not found for guild {guild_id}")
                return

            if len(category.channels) >= 49:
                try:
                    await member.send("Voice channels are at capacity right now. Try again later.")
                except discord.Forbidden:
                    pass
                try:
                    await member.move_to(None)
                except Exception:
                    pass
                log.warning(f"Category {category_id} at capacity ({len(category.channels)} channels)")
                return

            # Create temp channel
            channel = await member.guild.create_voice_channel(
                name, category=category, user_limit=int(limit)
            )
            try:
                await channel.set_permissions(self.bot.user, connect=True, read_messages=True)
                await channel.set_permissions(member, connect=True, read_messages=True)
                # Mod role gets connect + view on all temp channels
                if mod_role_id:
                    role = member.guild.get_role(mod_role_id)
                    if role:
                        await channel.set_permissions(role, connect=True, view_channel=True)
                await member.move_to(channel)
            except Exception:
                try:
                    await channel.delete()
                except Exception:
                    pass
                raise

            c.execute("INSERT INTO voiceChannel VALUES (?, ?)", (member.id, channel.id))
            conn.commit()

            asyncio.create_task(self._monitor_channel(channel, member.id))

        except Exception as e:
            log.error(f"Error creating temp channel for {member}: {e}", exc_info=True)
        finally:
            conn.close()

    # --- User commands ---

    @commands.command()
    async def help(self, ctx):
        embed = discord.Embed(title="VoiceGeek", color=0x7289da)
        embed.set_author(name=ctx.guild.me.display_name, icon_url=ctx.guild.me.display_avatar.url)

        embed.add_field(name='Getting Started', value=(
            'Join the **Join To Create** voice channel to get your own private VC.\n'
            'Your channel is automatically deleted when everyone leaves.\n'
            'Each channel has a built-in text chat (click the chat icon in voice).'
        ), inline=False)

        embed.add_field(name='Channel Controls', value=(
            '`.voice lock` / `.voice unlock` - control who can join (mods can always join)\n'
            '`.voice ghost` / `.voice unghost` - hide/show your channel\n'
            '`.voice name <name>` - rename your channel\n'
            '`.voice limit <number>` - set max users (0 = unlimited)'
        ), inline=False)

        embed.add_field(name='User Management', value=(
            '`.voice permit @user` - allow a specific user to join (even when locked)\n'
            '`.voice kick @user` - remove someone (they can rejoin)\n'
            '`.voice reject @user` - remove and block someone\n'
            '`.voice unreject @user` - unblock someone you rejected'
        ), inline=False)

        embed.add_field(name='Ownership', value=(
            '`.voice transfer @user` - give your channel to someone else\n'
            '`.voice claim` - take ownership if the owner left\n'
            '`.voice info` - see who owns the channel you\'re in'
        ), inline=False)

        if self.is_mod(ctx.author):
            embed.add_field(name='Mod Commands', value=(
                '`.voice forcedelete` - delete any temp channel you\'re in\n'
                '`.voice forceclaim` - take ownership of any temp channel'
            ), inline=False)

        if ctx.author.guild_permissions.administrator:
            embed.add_field(name='Admin Commands', value=(
                '`.voice setup` - configure VoiceGeek for this server\n'
                '`.setlimit <number>` - set default channel limit server-wide'
            ), inline=False)

        await ctx.send(embed=embed)

    @commands.group()
    async def voice(self, ctx):
        pass

    @voice.command()
    async def setup(self, ctx):
        if not ctx.author.guild_permissions.administrator:
            await ctx.send(f"{ctx.author.mention} You need Administrator permission to set up VoiceGeek.")
            return

        conn = get_db()
        try:
            c = conn.cursor()

            def check(m):
                return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id

            await ctx.send("**You have 60 seconds to answer each question.**")

            # Step 1: Category
            await ctx.send("**Enter the name of the category to create channels in (e.g. Voice Channels):**")
            try:
                cat_msg = await self.bot.wait_for('message', check=check, timeout=60.0)
            except asyncio.TimeoutError:
                await ctx.send("Took too long to answer!")
                return

            new_cat = await ctx.guild.create_category_channel(cat_msg.content)

            # Step 2: Trigger VC
            await ctx.send("**Enter the name of the join-to-create voice channel (e.g. Join To Create):**")
            try:
                ch_msg = await self.bot.wait_for('message', check=check, timeout=60.0)
            except asyncio.TimeoutError:
                await ctx.send("Took too long to answer!")
                return

            trigger_channel = await ctx.guild.create_voice_channel(ch_msg.content, category=new_cat)

            # Step 3: Mod role
            await ctx.send("**Mention or paste the ID of the moderator role (members with this role can forcedelete/forceclaim):**")
            try:
                mod_msg = await self.bot.wait_for('message', check=check, timeout=60.0)
            except asyncio.TimeoutError:
                await ctx.send("Took too long to answer!")
                return

            mod_role_id = 0
            if mod_msg.role_mentions:
                mod_role_id = mod_msg.role_mentions[0].id
            else:
                try:
                    mod_role_id = int(mod_msg.content.strip().strip('<@&>'))
                except ValueError:
                    await ctx.send("Couldn't parse that as a role. Skipping mod role (only admins will have mod powers).")

            # Step 4: Creator role (optional)
            await ctx.send("**Mention or paste the ID of the role required to create channels (e.g. Server Booster). Type `skip` to allow everyone:**")
            try:
                creator_msg = await self.bot.wait_for('message', check=check, timeout=60.0)
            except asyncio.TimeoutError:
                await ctx.send("Took too long to answer!")
                return

            creator_role_id = 0
            if creator_msg.content.strip().lower() == 'skip':
                pass
            elif creator_msg.role_mentions:
                creator_role_id = creator_msg.role_mentions[0].id
            else:
                try:
                    creator_role_id = int(creator_msg.content.strip().strip('<@&>'))
                except ValueError:
                    await ctx.send("Couldn't parse that as a role. Anyone will be able to create channels.")

            c.execute("INSERT INTO guild VALUES (?, ?, ?, ?, ?, ?)",
                      (ctx.guild.id, ctx.author.id, trigger_channel.id, new_cat.id, mod_role_id, creator_role_id))
            conn.commit()

            summary = f"**Setup complete!**\n"
            summary += f"Category: {new_cat.name}\n"
            summary += f"Trigger VC: {trigger_channel.name}\n"
            mod_role = ctx.guild.get_role(mod_role_id)
            summary += f"Mod role: {mod_role.mention if mod_role else 'Admins only'}\n"
            creator_role = ctx.guild.get_role(creator_role_id)
            summary += f"Creator role: {creator_role.mention if creator_role else 'Everyone'}"
            await ctx.send(summary)

        except Exception as e:
            log.error(f"Error in voice setup: {e}", exc_info=True)
            await ctx.send("Something went wrong during setup. Check bot logs.")
        finally:
            conn.close()

    @commands.command()
    async def setlimit(self, ctx, num: int):
        if not ctx.author.guild_permissions.administrator:
            await ctx.send(f"{ctx.author.mention} You need Administrator permission to change this.")
            return
        if num < 0 or num > 99:
            await ctx.send(f"{ctx.author.mention} Limit must be between 0 and 99.")
            return

        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT * FROM guildSettings WHERE guildID = ?", (ctx.guild.id,))
            if c.fetchone() is None:
                c.execute("INSERT INTO guildSettings VALUES (?, ?, ?)",
                          (ctx.guild.id, f"{ctx.author.name}'s channel", num))
            else:
                c.execute("UPDATE guildSettings SET channelLimit = ? WHERE guildID = ?", (num, ctx.guild.id))
            conn.commit()
            await ctx.send(f"Default channel limit set to {num}.")
        finally:
            conn.close()

    @voice.command()
    async def lock(self, ctx):
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            overwrite.connect = False
            await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
            await ctx.send(f'{ctx.author.mention} Voice chat locked!')
        finally:
            conn.close()

    @voice.command()
    async def unlock(self, ctx):
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            overwrite.connect = True
            await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
            await ctx.send(f'{ctx.author.mention} Voice chat unlocked!')
        finally:
            conn.close()

    @voice.command()
    async def ghost(self, ctx):
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            overwrite.view_channel = False
            await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
            await ctx.send(f'{ctx.author.mention} Your channel is now hidden.')
        finally:
            conn.close()

    @voice.command()
    async def unghost(self, ctx):
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            overwrite.view_channel = None
            await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
            await ctx.send(f'{ctx.author.mention} Your channel is now visible.')
        finally:
            conn.close()

    @voice.command(aliases=["allow"])
    async def permit(self, ctx, member: discord.Member):
        if member.id == ctx.author.id:
            await ctx.send(f"{ctx.author.mention} You can't permit yourself, you already have access.")
            return
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            overwrite = channel.overwrites_for(member)
            overwrite.connect = True
            await channel.set_permissions(member, overwrite=overwrite)
            await ctx.send(f'{ctx.author.mention} Permitted {member.name} to join the channel.')
        finally:
            conn.close()

    @voice.command()
    async def kick(self, ctx, member: discord.Member):
        if member.id == ctx.author.id:
            await ctx.send(f"{ctx.author.mention} You can't kick yourself.")
            return
        if member.bot:
            await ctx.send(f"{ctx.author.mention} You can't kick a bot.")
            return
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            if self.is_mod(member):
                await ctx.send(f"{ctx.author.mention} You can't kick a mod from your channel.")
                return
            if member not in channel.members:
                await ctx.send(f"{ctx.author.mention} {member.name} isn't in your channel.")
                return
            await member.move_to(None)
            await ctx.send(f'{ctx.author.mention} Kicked {member.name} from the channel.')
        finally:
            conn.close()

    @voice.command(aliases=["deny", "ban"])
    async def reject(self, ctx, member: discord.Member):
        if member.id == ctx.author.id:
            await ctx.send(f"{ctx.author.mention} You can't reject yourself.")
            return
        if member.bot:
            await ctx.send(f"{ctx.author.mention} You can't reject a bot.")
            return
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            if self.is_mod(member):
                await ctx.send(f"{ctx.author.mention} You can't reject a mod from your channel.")
                return
            if member in channel.members:
                await member.move_to(None)
            overwrite = channel.overwrites_for(member)
            overwrite.connect = False
            await channel.set_permissions(member, overwrite=overwrite)
            await ctx.send(f'{ctx.author.mention} Rejected {member.name} from the channel.')
        finally:
            conn.close()

    @voice.command(aliases=["unban"])
    async def unreject(self, ctx, member: discord.Member):
        if member.id == ctx.author.id:
            await ctx.send(f"{ctx.author.mention} You can't unreject yourself.")
            return
        if member.bot:
            await ctx.send(f"{ctx.author.mention} You can't unreject a bot.")
            return
        conn = get_db()
        try:
            channel = self._get_user_channel(conn.cursor(), ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            await channel.set_permissions(member, overwrite=None)
            await ctx.send(f'{ctx.author.mention} Unblocked {member.name} from the channel.')
        finally:
            conn.close()

    @voice.command()
    async def transfer(self, ctx, member: discord.Member):
        if member.id == ctx.author.id:
            await ctx.send(f"{ctx.author.mention} You already own the channel.")
            return

        conn = get_db()
        try:
            c = conn.cursor()
            channel = self._get_user_channel(c, ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            if member not in channel.members:
                await ctx.send(f"{ctx.author.mention} That user isn't in your channel.")
                return
            c.execute("UPDATE voiceChannel SET userID = ? WHERE voiceID = ?", (member.id, channel.id))
            conn.commit()

            c.execute("SELECT channelName FROM userSettings WHERE userID = ?", (member.id,))
            name_row = c.fetchone()
            new_name = name_row[0] if name_row else f"{member.name}'s channel"
            try:
                await channel.edit(name=new_name)
            except Exception as e:
                log.warning(f"Failed to rename channel on transfer: {e}")

            await ctx.send(f'{ctx.author.mention} Transferred ownership to {member.mention}.')
        finally:
            conn.close()

    @voice.command()
    async def info(self, ctx):
        if ctx.author.voice is None or ctx.author.voice.channel is None:
            await ctx.send(f"{ctx.author.mention} You're not in a voice channel.")
            return

        conn = get_db()
        try:
            c = conn.cursor()
            vc = ctx.author.voice.channel
            owner_id = self._get_channel_owner(c, vc.id)
            if owner_id is None:
                await ctx.send(f"{ctx.author.mention} This isn't a VoiceGeek channel.")
                return

            owner = ctx.guild.get_member(owner_id)
            owner_str = owner.mention if owner else f"Unknown (ID: {owner_id})"

            embed = discord.Embed(title=vc.name, color=0x7289da)
            embed.add_field(name="Owner", value=owner_str, inline=True)
            embed.add_field(name="Members", value=str(len(vc.members)), inline=True)
            if vc.user_limit > 0:
                embed.add_field(name="Limit", value=str(vc.user_limit), inline=True)
            await ctx.send(embed=embed)
        finally:
            conn.close()

    @voice.command()
    async def limit(self, ctx, limit: int):
        if limit < 0 or limit > 99:
            await ctx.send(f"{ctx.author.mention} Limit must be between 0 and 99.")
            return
        conn = get_db()
        try:
            c = conn.cursor()
            channel = self._get_user_channel(c, ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            await channel.edit(user_limit=limit)
            await ctx.send(f'{ctx.author.mention} Channel limit set to {limit}.')
            c.execute("SELECT channelName FROM userSettings WHERE userID = ?", (ctx.author.id,))
            if c.fetchone() is None:
                c.execute("INSERT INTO userSettings VALUES (?, ?, ?)",
                          (ctx.author.id, f"{ctx.author.name}'s channel", limit))
            else:
                c.execute("UPDATE userSettings SET channelLimit = ? WHERE userID = ?", (limit, ctx.author.id))
            conn.commit()
        finally:
            conn.close()

    @voice.command()
    async def name(self, ctx, *, name):
        conn = get_db()
        try:
            c = conn.cursor()
            channel = self._get_user_channel(c, ctx.author.id)
            if channel is None:
                await ctx.send(f"{ctx.author.mention} You don't own a channel.")
                return
            await channel.edit(name=name)
            await ctx.send(f'{ctx.author.mention} Channel renamed to {name}.')
            c.execute("SELECT channelName FROM userSettings WHERE userID = ?", (ctx.author.id,))
            if c.fetchone() is None:
                c.execute("INSERT INTO userSettings VALUES (?, ?, ?)", (ctx.author.id, name, 0))
            else:
                c.execute("UPDATE userSettings SET channelName = ? WHERE userID = ?", (name, ctx.author.id))
            conn.commit()
        finally:
            conn.close()

    @voice.command()
    async def claim(self, ctx):
        if ctx.author.voice is None or ctx.author.voice.channel is None:
            await ctx.send(f"{ctx.author.mention} You're not in a voice channel.")
            return

        conn = get_db()
        try:
            c = conn.cursor()
            vc = ctx.author.voice.channel
            c.execute("SELECT userID FROM voiceChannel WHERE voiceID = ?", (vc.id,))
            row = c.fetchone()
            if row is None:
                await ctx.send(f"{ctx.author.mention} You can't claim that channel.")
                return

            owner_id = row[0]
            for m in vc.members:
                if m.id == owner_id:
                    owner = ctx.guild.get_member(owner_id)
                    owner_name = owner.mention if owner else f"user {owner_id}"
                    await ctx.send(f"{ctx.author.mention} This channel is already owned by {owner_name}!")
                    return

            left_at = self._owner_left_at.get(vc.id)
            if left_at and (time.time() - left_at) < 30:
                remaining = int(30 - (time.time() - left_at))
                await ctx.send(f"{ctx.author.mention} The owner just disconnected. Try again in {remaining}s.")
                return

            c.execute("UPDATE voiceChannel SET userID = ? WHERE voiceID = ?", (ctx.author.id, vc.id))
            conn.commit()
            self._owner_left_at.pop(vc.id, None)

            c.execute("SELECT channelName FROM userSettings WHERE userID = ?", (ctx.author.id,))
            name_row = c.fetchone()
            new_name = name_row[0] if name_row else f"{ctx.author.name}'s channel"
            try:
                await vc.edit(name=new_name)
            except Exception as e:
                log.warning(f"Failed to rename channel on claim: {e}")

            await ctx.send(f"{ctx.author.mention} You are now the owner of the channel!")
        finally:
            conn.close()

    # --- Mod commands ---

    @voice.command()
    async def forcedelete(self, ctx):
        if not self.is_mod(ctx.author):
            await ctx.send(f"{ctx.author.mention} You don't have permission to do that.")
            return
        if ctx.author.voice is None or ctx.author.voice.channel is None:
            await ctx.send(f"{ctx.author.mention} You need to be in a voice channel.")
            return

        conn = get_db()
        try:
            c = conn.cursor()
            vc = ctx.author.voice.channel
            owner_id = self._get_channel_owner(c, vc.id)
            if owner_id is None:
                await ctx.send(f"{ctx.author.mention} This isn't a VoiceGeek channel.")
                return

            try:
                await vc.delete()
            except Exception as e:
                log.warning(f"forcedelete failed to delete channel {vc.id}: {e}")
                await ctx.send(f"{ctx.author.mention} Failed to delete the channel.")
                return

            self._deletion_cooldowns[owner_id] = time.time()
            self._owner_left_at.pop(vc.id, None)
            c.execute("DELETE FROM voiceChannel WHERE voiceID = ?", (vc.id,))
            conn.commit()

            log.info(f"Mod {ctx.author} force-deleted channel {vc.id} (owner: {owner_id})")
            try:
                await ctx.send(f"{ctx.author.mention} Channel deleted.")
            except Exception:
                pass
        finally:
            conn.close()

    @voice.command()
    async def forceclaim(self, ctx):
        if not self.is_mod(ctx.author):
            await ctx.send(f"{ctx.author.mention} You don't have permission to do that.")
            return
        if ctx.author.voice is None or ctx.author.voice.channel is None:
            await ctx.send(f"{ctx.author.mention} You need to be in a voice channel.")
            return

        conn = get_db()
        try:
            c = conn.cursor()
            vc = ctx.author.voice.channel
            owner_id = self._get_channel_owner(c, vc.id)
            if owner_id is None:
                await ctx.send(f"{ctx.author.mention} This isn't a VoiceGeek channel.")
                return

            if owner_id == ctx.author.id:
                await ctx.send(f"{ctx.author.mention} You already own this channel.")
                return

            c.execute("UPDATE voiceChannel SET userID = ? WHERE voiceID = ?", (ctx.author.id, vc.id))
            conn.commit()
            self._owner_left_at.pop(vc.id, None)

            c.execute("SELECT channelName FROM userSettings WHERE userID = ?", (ctx.author.id,))
            name_row = c.fetchone()
            new_name = name_row[0] if name_row else f"{ctx.author.name}'s channel"
            try:
                await vc.edit(name=new_name)
            except Exception as e:
                log.warning(f"Failed to rename channel on forceclaim: {e}")

            await ctx.send(f"{ctx.author.mention} You now own this channel.")
            log.info(f"Mod {ctx.author} force-claimed channel {vc.id} (was: {owner_id})")
        finally:
            conn.close()


async def setup(bot):
    await bot.add_cog(Voice(bot))
