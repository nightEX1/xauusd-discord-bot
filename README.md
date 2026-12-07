# XAUUSD Discord Bot

Discord bot for XAUUSD signal, lot/risk calculation, ForexFactory news, periodic usage reminders, and news alerts 30 minutes before release.

## Commands

- `/signal` or `signal` — live XAUUSD price and AI signal
- `/calculate capital:1000 lot:0.01` or `คำนวน ทุน 1000 lot 0.01` — lot and risk guidance
- `/news` or `ดึงข่าว` — ForexFactory calendar

The bot also posts command usage every 10 minutes and sends `@everyone` alerts for upcoming calendar events within 30 minutes.

## Run

The attached `Bot.env` file is the user-provided configuration file. Keep this repository private and rotate all credentials if the repository is ever exposed.

For the Python bot source, install `discord.py` and `requests`, configure the environment variables required by the source, then run:

```bash
python3 discord_xauusd_bot.py
```
