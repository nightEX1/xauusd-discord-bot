import asyncio
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html import unescape
from zoneinfo import ZoneInfo

import discord
import requests
from discord import app_commands
from discord.ext import commands, tasks

# Secrets are read from environment variables; do not hardcode them in the source.
BOT_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
OPENROUTER_KEY = os.environ["OPENROUTER_API_KEY"]
TWELVEDATA_KEY = os.environ["TWELVEDATA_API_KEY"]
TARGET_CHANNEL_ID = int(os.environ.get("DISCORD_CHANNEL_ID", "1579483681632817302"))
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
AI_MODEL = "openrouter/free"
FEED_TIMEZONE = ZoneInfo("America/New_York")
DISPLAY_TIMEZONE = ZoneInfo("Asia/Bangkok")
notified_news = set()

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


def call_ai(messages, max_tokens=500):
    payload = {
        "model": AI_MODEL,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "reasoning": {"effort": "none", "exclude": True},
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    response = requests.post(
        OPENROUTER_URL,
        headers={"Authorization": f"Bearer {OPENROUTER_KEY}", "Content-Type": "application/json"},
        json=payload,
        timeout=45,
    )
    response.raise_for_status()
    data = response.json()
    content = (data.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
    if not content:
        raise RuntimeError("AI returned empty content")
    return json.loads(content)


def live_gold_data():
    quote = requests.get(
        "https://api.twelvedata.com/price",
        params={"symbol": "XAU/USD", "apikey": TWELVEDATA_KEY},
        timeout=20,
    )
    quote.raise_for_status()
    current = float(quote.json()["price"])
    series = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": "XAU/USD", "interval": "15min", "outputsize": 2, "apikey": TWELVEDATA_KEY, "format": "JSON"},
        timeout=20,
    )
    series.raise_for_status()
    values = series.json().get("values", [])
    if len(values) < 2:
        raise RuntimeError("TwelveData returned fewer than two candles")
    previous = float(values[1]["close"])
    change = current - previous
    return {
        "current": current,
        "previous": previous,
        "change": change,
        "pips": abs(change) * 100,
        "candle_time": values[1].get("datetime", "unknown"),
    }


def signal_embed(data, result):
    signal = str(result.get("signal", "HOLD")).upper()
    color = {"BUY": 0x2ECC71, "SELL": 0xE74C3C}.get(signal, 0xF1C40F)
    return discord.Embed(
        title=f"💥 XAUUSD Signal: {signal} 💥",
        description=(
            f"**ราคาปัจจุบัน (Live):** **{data['current']:.4f} USD**\n\n"
            f"**ราคาแท่งก่อนหน้า 15m:** {data['previous']:.4f} USD\n"
            f"**เวลาแท่งอ้างอิง:** {data['candle_time']}\n\n"
            f"**โอกาสไปต่อ**\n{result.get('outlook', 'N/A')}\n\n"
            f"🎯 **TP (Take Profit)**\n{result.get('tp', 'N/A')} USD\n\n"
            f"🛑 **SL (Stop Loss)**\n{result.get('sl', 'N/A')} USD\n\n"
            f"📈 **ความผันผวน (15m)**\n{data['pips']:.2f} pip ({data['change']:+.4f} USD)\n\n"
            f"📊 **ความแม่นยำที่ AI ประเมิน**\n{result.get('accuracy_percent', 'N/A')}%"
        ),
        color=color,
        timestamp=datetime.now(timezone.utc),
    ).add_field(name="💬 เหตุผล", value=str(result.get("reason", "N/A"))[:1024], inline=False).set_footer(
        text="XAUUSD Signal Bot • Live data"
    )


def fetch_forexfactory_events():
    # ForexFactory's primary page is Cloudflare-protected in some environments.
    # This is the public weekly XML calendar feed published for the same calendar.
    response = requests.get(
        "https://nfs.faireconomy.media/ff_calendar_thisweek.xml",
        headers={"User-Agent": "XAUUSD-Discord-Bot/1.0"},
        timeout=30,
    )
    response.raise_for_status()
    root = ET.fromstring(response.content)
    events = []
    for node in root.findall("event"):
        def text(name):
            value = node.findtext(name, default="")
            return unescape(value.strip())
        impact = text("impact").lower()
        impact_key = "high" if "high" in impact else "medium" if "medium" in impact else "low" if "low" in impact else "holiday"
        events.append({
            "title": text("title"), "country": text("country"), "date": text("date"),
            "time": text("time"), "impact": impact_key,
            "forecast": text("forecast"), "previous": text("previous"),
        })
    return events


def news_color(impact):
    return {"holiday": 0xFFFFFF, "low": 0xF1C40F, "medium": 0xE67E22, "high": 0xE74C3C}.get(impact, 0x95A5A6)


def news_label(impact):
    return {"holiday": "ขาว • Holiday", "low": "เหลือง • Low", "medium": "ส้ม • Medium", "high": "แดง • High"}.get(impact, impact)


def news_embeds(events):
    grouped = {"high": [], "medium": [], "low": [], "holiday": []}
    for event in events:
        grouped.setdefault(event["impact"], []).append(event)
    embeds = []
    for impact in ("high", "medium", "low", "holiday"):
        items = grouped[impact]
        if not items:
            continue
        lines = []
        for event in items[:20]:
            extra = []
            if event["forecast"]: extra.append(f"คาดการณ์ {event['forecast']}")
            if event["previous"]: extra.append(f"ก่อนหน้า {event['previous']}")
            suffix = f" — {' | '.join(extra)}" if extra else ""
            lines.append(f"**{event['date']} {event['time']}** • `{event['country']}` • {event['title']}{suffix}")
        embeds.append(discord.Embed(title=f"📰 ForexFactory News • {news_label(impact)}", description="\n".join(lines), color=news_color(impact), timestamp=datetime.now(timezone.utc)).set_footer(text="Source: ForexFactory calendar feed"))
    return embeds


def parse_news_datetime(event):
    raw = f"{event['date']} {event['time']}"
    for pattern in ("%m-%d-%Y %I:%M%p", "%m-%d-%Y %I%p"):
        try:
            return datetime.strptime(raw, pattern).replace(tzinfo=FEED_TIMEZONE)
        except ValueError:
            pass
    return None


def usage_embed():
    return discord.Embed(
        title="📌 วิธีใช้คำสั่ง XAUUSD Bot",
        description=(
            "`/signal` หรือพิมพ์ `signal` — ราคาจริง + AI Signal\n"
            "`/calculate capital:1000 lot:0.01` — คำนวณทุนและ Lot\n"
            "`/news` หรือพิมพ์ `ดึงข่าว` — ข่าว ForexFactory\n\n"
            "ระบบ AI มีเฉพาะ Calculate และ Signal ส่วนข่าวเป็นข้อมูลจากปฏิทิน ForexFactory"
        ),
        color=0x3498DB,
        timestamp=datetime.now(timezone.utc),
    ).set_footer(text="วิธีใช้จะแจ้งเตือนทุก 10 นาที")


async def get_target_channel():
    channel = bot.get_channel(TARGET_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(TARGET_CHANNEL_ID)
        except Exception as exc:
            print(f"Cannot fetch target channel: {exc}")
    return channel


@tasks.loop(minutes=10)
async def usage_reminder_loop():
    channel = await get_target_channel()
    if channel:
        await channel.send(embed=usage_embed())


@tasks.loop(minutes=1)
async def news_alert_loop():
    try:
        events = await asyncio.to_thread(fetch_forexfactory_events)
        now_feed = datetime.now(FEED_TIMEZONE)
        channel = await get_target_channel()
        if not channel:
            return
        for event in events:
            event_time = parse_news_datetime(event)
            if event_time is None:
                continue
            minutes_left = (event_time - now_feed).total_seconds() / 60
            key = (event["date"], event["time"], event["country"], event["title"])
            if key in notified_news or not (0 <= minutes_left <= 30):
                continue
            notified_news.add(key)
            local_time = event_time.astimezone(DISPLAY_TIMEZONE).strftime("%d/%m/%Y %H:%M")
            embed = discord.Embed(
                title=f"🚨 ข่าวกำลังจะออก • {news_label(event['impact'])}",
                description=(
                    f"**ข่าว:** {event['title']}\n"
                    f"**ประเทศ:** {event['country']}\n"
                    f"**เวลาไทย:** {local_time}\n"
                    f"**เหลืออีก:** **{max(0, int(minutes_left))} นาที**\n\n"
                    f"Forecast: {event['forecast'] or 'N/A'}\n"
                    f"Previous: {event['previous'] or 'N/A'}"
                ),
                color=news_color(event["impact"]),
                timestamp=datetime.now(timezone.utc),
            ).set_footer(text="แจ้งเตือนล่วงหน้า 30 นาที • ForexFactory")
            await channel.send(
                content="@everyone",
                embed=embed,
                allowed_mentions=discord.AllowedMentions(everyone=True),
            )
        # Keep memory bounded while allowing the weekly feed to refresh.
        if len(notified_news) > 2000:
            notified_news.clear()
    except Exception as exc:
        print(f"News alert loop error: {exc}")


async def run_signal(channel):
    data = await asyncio.to_thread(live_gold_data)
    result = await asyncio.to_thread(call_ai, [
        {"role": "system", "content": "วิเคราะห์ XAUUSD แบบมืออาชีพ ตอบ JSON เท่านั้น ห้ามอ้างว่ามี backtest จริงถ้าไม่มีข้อมูล"},
        {"role": "user", "content": json.dumps(data, ensure_ascii=False) + " ให้คีย์ signal (BUY/SELL/HOLD), outlook, tp, sl, accuracy_percent, reason"},
    ])
    await channel.send(embed=signal_embed(data, result))


async def run_calculate(channel, capital, lot):
    result = await asyncio.to_thread(call_ai, [
        {"role": "system", "content": "คุณเป็นผู้ช่วยจัดการความเสี่ยง XAUUSD ตอบ JSON เท่านั้น แนะนำอย่างระมัดระวัง ไม่รับประกันกำไร"},
        {"role": "user", "content": f"ทุน {capital} USD, lot ปัจจุบัน {lot}. แนะนำ lot ที่เหมาะสม ความเสี่ยงต่อไม้เป็น USD และเปอร์เซ็นต์ เหตุผล และคำเตือน โดยมีคีย์ recommended_lot, risk_usd, risk_percent, stop_loss_guidance, reason"},
    ])
    embed = discord.Embed(title="🧮 คำนวณ Lot และความเสี่ยง", description=(f"ทุน: **{capital:,.2f} USD**\nLot ที่ใส่: **{lot}**\n\nLot แนะนำ: **{result.get('recommended_lot', 'N/A')}**\nความเสี่ยง: **{result.get('risk_usd', 'N/A')} USD ({result.get('risk_percent', 'N/A')}%)**\n\nคำแนะนำ SL: {result.get('stop_loss_guidance', 'N/A')}"), color=0x3498DB, timestamp=datetime.now(timezone.utc)).add_field(name="เหตุผลและคำเตือน", value=str(result.get("reason", "N/A"))[:1024], inline=False)
    await channel.send(embed=embed)


@bot.event
async def on_ready():
    try:
        await bot.tree.sync()
    except Exception as exc:
        print(f"Slash sync failed: {exc}")
    if not usage_reminder_loop.is_running():
        usage_reminder_loop.start()
    if not news_alert_loop.is_running():
        news_alert_loop.start()
    print(f"Logged in as {bot.user} | target channel {TARGET_CHANNEL_ID}")


@bot.event
async def on_message(message):
    if message.author.bot:
        return
    text = message.content.strip()
    lowered = text.lower()
    try:
        if lowered in ("ดึงข่าว", "/ดึงข่าว", "news", "/news"):
            events = await asyncio.to_thread(fetch_forexfactory_events)
            embeds = news_embeds(events)
            await message.channel.send(content=f"📰 ข่าว ForexFactory สัปดาห์นี้ ({len(events)} รายการ)", embeds=embeds[:10])
        elif lowered.startswith(("คำนวน", "คำนวณ", "/คำนวน", "/คำนวณ", "calculate", "/calculate")):
            nums = re.findall(r"\d+(?:\.\d+)?", text)
            if not nums:
                await message.channel.send("ใช้รูปแบบ `คำนวน ทุน 1000 lot 0.01` หรือ `/calculate capital:1000 lot:0.01`")
            else:
                capital = float(nums[0]); lot = float(nums[1]) if len(nums) > 1 else 0.01
                await run_calculate(message.channel, capital, lot)
        elif lowered in ("signal", "/signal", "สัญญาณ", "/สัญญาณ"):
            await run_signal(message.channel)
    except Exception as exc:
        await message.channel.send(embed=discord.Embed(title="เกิดข้อผิดพลาด", description=str(exc)[:4000], color=0xE74C3C))
    await bot.process_commands(message)


@bot.tree.command(name="news", description="ดึงข่าว ForexFactory พร้อมสีระดับข่าวและวันเวลา")
async def news_command(interaction: discord.Interaction):
    await interaction.response.defer()
    events = await asyncio.to_thread(fetch_forexfactory_events)
    await interaction.followup.send(content=f"📰 ข่าว ForexFactory สัปดาห์นี้ ({len(events)} รายการ)", embeds=news_embeds(events)[:10])


@bot.tree.command(name="calculate", description="คำนวณทุนและ Lot พร้อมคำแนะนำจาก AI")
@app_commands.describe(capital="เงินทุน USD", lot="Lot ปัจจุบัน หรือ 0.01")
async def calculate_command(interaction: discord.Interaction, capital: float, lot: float = 0.01):
    await interaction.response.defer()
    await run_calculate(interaction.channel, capital, lot)


@bot.tree.command(name="signal", description="ส่งสัญญาณ XAUUSD จากราคาจริงและ AI")
async def signal_command(interaction: discord.Interaction):
    await interaction.response.defer()
    await run_signal(interaction.channel)


if __name__ == "__main__":
    bot.run(BOT_TOKEN)
