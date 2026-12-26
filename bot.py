import os
import csv
import json
import asyncio
import aiohttp
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv, set_key
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile

ENV_PATH = ".env"
MEMORY_FILE = "state_memory.json"
CSV_FILE = "drops_log.csv"
load_dotenv(ENV_PATH)

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN")
TG_CHAT_ID = os.getenv("TG_CHAT_ID")
PANDASCORE_TOKEN = os.getenv("PANDASCORE_TOKEN")
PARLAY_API_KEY = os.getenv("PARLAY_API_KEY")

if not TG_BOT_TOKEN:
    raise ValueError("Нет TG_BOT_TOKEN в .env!")

bot = Bot(token=TG_BOT_TOKEN)
dp = Dispatcher()

TARGET_LEAGUES = ["epl", "european pro league", "cct", "pinnacle", "res", "ultras", "epulze", "nodwin"]
LOCAL_TZ = timezone(timedelta(hours=4))

state = {
    "is_running": True,
    "auto_odds": False,
    "sport_filter": "all",
    "min_drop": 8.0,
    "history": [],
    "live_matches": [],
    "upcoming_matches": [],
    "odds_cards": [],
    "owner_id": int(TG_CHAT_ID) if TG_CHAT_ID and TG_CHAT_ID.isdigit() else None,
    "last_check": "Еще не было",
    "api_status": "Ожидание...",
    "odds_status": "Ожидает замера",
    "current_view": "dashboard"
}

match_memory = {}
odds_memory = {}

PS_API = "https://api.pandascore" + ".co"
PARLAY_API = "https://parlay-api" + ".com/v1"

def load_memory():
    global odds_memory
    if os.path.isfile(MEMORY_FILE):
        try:
            with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                cutoff = datetime.now().timestamp() - 604800; odds_memory = {k: v for k, v in data.get("odds", {}).items() if v.get("ts", datetime.now().timestamp()) >= cutoff}
                state["history"] = data.get("history", [])[-20:]
        except Exception:
            odds_memory = {}

def save_memory():
    try:
        with open(MEMORY_FILE, "w", encoding="utf-8") as f:
            json.dump({"odds": {k: v for k, v in odds_memory.items() if v.get("ts", datetime.now().timestamp()) >= datetime.now().timestamp() - 604800}, "history": state["history"][-20:]}, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def is_owner(uid: int) -> bool:
    if state["owner_id"] is None:
        state["owner_id"] = uid
        set_key(ENV_PATH, "TG_CHAT_ID", str(uid))
        return True
    return uid == state["owner_id"]

def log_csv(row: list):
    exists = os.path.isfile(CSV_FILE)
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        if not exists:
            w.writerow(["Время", "Источник", "Турнир", "Матч", "Детали", "Изменение"])
        w.writerow(row)

def format_local_time(iso_str: str) -> str:
    if not iso_str or len(iso_str) < 16:
        return "Скоро"
    try:
        dt_utc = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt_utc.astimezone(LOCAL_TZ).strftime("%d.%m %H:%M (UTC+4)")
    except Exception:
        return iso_str[11:16] + " UTC"

def is_target_league(name: str) -> bool:
    return any(t in name.lower() for t in TARGET_LEAGUES)

def get_dashboard_kb() -> InlineKeyboardMarkup:
    t_lbl = "⏸ Пауза эфира" if state["is_running"] else "▶️ Старт эфира"
    ao_lbl = "🤖 Авто-кэфы: ВКЛ" if state["auto_odds"] else "🤖 Авто-кэфы: ВЫКЛ"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🔄 Обновить эфир", callback_data="refresh"),
            InlineKeyboardButton(text="📉 Замерить кэфы", callback_data="check_odds")
        ],
        [
            InlineKeyboardButton(text=f"🔴 LIVE ({len(state['live_matches'])})", callback_data="view_live"),
            InlineKeyboardButton(text=f"⏳ Расписание ({len(state['upcoming_matches'])})", callback_data="view_upcoming"),
            InlineKeyboardButton(text=f"💰 Линия ({len(state['odds_cards'])})", callback_data="view_odds")
        ],
        [
            InlineKeyboardButton(text="🌐 Все", callback_data="flt_all"),
            InlineKeyboardButton(text="🛡 Dota 2", callback_data="flt_dota2"),
            InlineKeyboardButton(text="🔫 CS2", callback_data="flt_csgo"),
            InlineKeyboardButton(text=t_lbl, callback_data="toggle")
        ],
        [
            InlineKeyboardButton(text=ao_lbl, callback_data="toggle_autoodds"),
            InlineKeyboardButton(text="🎯 5%", callback_data="drop_5"),
            InlineKeyboardButton(text="🎯 8%", callback_data="drop_8"),
            InlineKeyboardButton(text="🎯 12%", callback_data="drop_12")
        ],
        [
            InlineKeyboardButton(text=f"📋 Лог ({len(state['history'])})", callback_data="view_history"),
            InlineKeyboardButton(text="📥 Скачать CSV", callback_data="export_csv"),
            InlineKeyboardButton(text="📖 Справка", callback_data="view_help")
        ]
    ])

def get_back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📉 Замерить кэфы", callback_data="check_odds"),
            InlineKeyboardButton(text="⬅️ Назад в панель", callback_data="view_dashboard")
        ]
    ])

def render_dashboard_text() -> str:
    st_icon = "🟢 Активен (15с)" if state["is_running"] else "⏸ На паузе"
    ao_icon = "🟢 Умный режим (3 мин при LIVE)" if state["auto_odds"] else "⚪ Вручную / при паузе"
    flt_names = {"all": "Все игры", "dota2": "Dota 2", "csgo": "CS2"}
    return (
        "💎 <b>ESPORTS TELEMETRY & ODDS MONITOR v2.0</b>\n"
        "<i>Аналитика пауз (PandaScore) + Рынки предсказаний (Parlay)</i>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📡 <b>Эфир:</b> {state['api_status']}\n"
        f"💰 <b>Котировки:</b> {state['odds_status']}\n"
        f"⚙️ <b>Трекер эфира:</b> {st_icon}\n"
        f"🤖 <b>Авто-замер кэфов:</b> {ao_icon}\n"
        f"🎯 <b>Фильтр:</b> {flt_names.get(state['sport_filter'], 'Все')} | <b>Порог:</b> от {state['min_drop']}%\n"
        f"🔴 <b>LIVE:</b> {len(state['live_matches'])} | ⏳ <b>Скоро:</b> {len(state['upcoming_matches'])}\n"
        f"🕒 <b>Срез:</b> {state['last_check']}\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )

def render_help_text() -> str:
    return (
        "📖 <b>УСТРОЙСТВО БОТА И ИНСТРУКЦИЯ (v2.0)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>1. Как работает система:</b>\n"
        "• <b>Эфир (PandaScore):</b> каждые 15 сек следит за играми, счетом и мгновенно ловит технические паузы. Целевые лиги (EPL, CCT и др.) помечаются значком 🔥.\n"
        "• <b>Котировки (Parlay API):</b> запоминает цену <b>открытия</b> и сравнивает с текущей на рынках Kalshi / Polymarket.\n\n"
        "<b>2. Кнопки управления:</b>\n"
        "• <b>📉 Замерить кэфы</b> — ручной срез котировок (также срабатывает сам при паузе матча).\n"
        "• <b>🤖 Авто-кэфы: ВКЛ/ВЫКЛ</b> — умный авто-опрос кэфов раз в 3 минуты (работает только когда в LIVE есть матчи).\n"
        "• <b>💰 Линия</b> — показывает кэф открытия ➔ текущий кэф и общий процент пролива.\n"
        "• <b>📥 Скачать CSV</b> — присылает таблицу всей статистики прямо в этот чат."
    )

def format_match_card(m: dict, is_live: bool) -> str:
    game = m.get("videogame", {}).get("name", "Esports")
    league = m.get("league", {}).get("name", "")
    serie = m.get("serie", {}).get("full_name", "")
    tourney = f"{league} {serie}".strip()
    target_tag = "🔥 <b>[TARGET]</b> " if is_target_league(tourney) else ""
    opps = m.get("opponents", [])
    t1 = opps[0]["opponent"]["name"] if len(opps) > 0 else "TBD"
    t2 = opps[1]["opponent"]["name"] if len(opps) > 1 else "TBD"
    res = m.get("results", [])
    s1 = res[0]["score"] if len(res) > 0 else 0
    s2 = res[1]["score"] if len(res) > 1 else 0
    bo = m.get("number_of_games", 1)
    status = m.get("status", "")
    if is_live:
        st_badge = "⏸ <b>ПАУЗА / ПЕРЕРЫВ</b>" if status in ["paused", "postponed"] else "🔴 <b>LIVE</b>"
        return f"{target_tag}🎮 <b>{game}</b> | <i>{tourney}</i>\n⚔️ <b>{t1}</b> [{s1} : {s2}] <b>{t2}</b> (BO{bo})\n📡 Статус: {st_badge}"
    time_str = format_local_time(m.get("begin_at", ""))
    return f"{target_tag}🎮 <b>{game}</b> | <i>{tourney}</i>\n⚔️ <b>{t1}</b> vs <b>{t2}</b> (BO{bo})\n🕒 Старт: <code>{time_str}</code>"

async def check_parlay_odds(trigger_reason: str = "Ручной замер"):
    if not PARLAY_API_KEY:
        state["odds_status"] = "❌ Нет PARLAY_API_KEY"
        return
    headers = {"X-API-Key": PARLAY_API_KEY, "Accept": "application/json"}
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get(f"{PARLAY_API}/sports", timeout=12) as s_resp:
            if s_resp.status != 200:
                state["odds_status"] = f"⚠️ Ошибка Parlay: {s_resp.status}"
                return
            sports = await s_resp.json()
        esports_keys = [s["key"] for s in sports if s.get("active") and "esports" in s.get("key", "").lower()]
        if not esports_keys:
            state["odds_status"] = "⚠️ Нет активных рынков"
            state["odds_cards"] = []
            return
        new_cards = []
        memory_changed = False
        for sp_key in esports_keys[:4]:
            url = f"{PARLAY_API}/sports/{sp_key}/odds?regions=eu,us&markets=h2h"
            async with session.get(url, timeout=12) as o_resp:
                if o_resp.status != 200:
                    continue
                events = await o_resp.json()
                for ev in events:
                    ev_id = ev.get("id", "")
                    title = ev.get("sport_title", sp_key)
                    home = ev.get("home_team", "Team 1")
                    away = ev.get("away_team", "Team 2")
                    bks = ev.get("bookmakers", [])
                    if not bks:
                        continue
                    bk = next((b for b in bks if "pinnacle" in b.get("key", "").lower()), bks[0])
                    bk_name = bk.get("title", "Bookmaker")
                    mkts = bk.get("markets", [])
                    if not mkts:
                        continue
                    outcomes_line = []
                    for out in mkts[0].get("outcomes", []):
                        o_name = out.get("name", "")
                        price = float(out.get("price", 0))
                        if price <= 1.0:
                            continue
                        mem_key = f"{ev_id}_{o_name}"
                        diff_tag = ""
                        if mem_key not in odds_memory:
                            odds_memory[mem_key] = {"open": price, "last": price, "ts": datetime.now().timestamp()}
                            memory_changed = True
                        else:
                            open_p = odds_memory[mem_key]["open"]
                            last_p = odds_memory[mem_key]["last"]
                            total_drop = ((open_p - price) / open_p) * 100 if open_p > 0 else 0
                            tick_drop = ((last_p - price) / last_p) * 100 if last_p > 0 else 0
                            if total_drop >= 3.0:
                                diff_tag = f" (откр. {open_p:.2f} 🔻<b>-{total_drop:.1f}%</b>)"
                            elif total_drop <= -3.0:
                                diff_tag = f" (откр. {open_p:.2f} 📈+{abs(total_drop):.1f}%)"
                            if (tick_drop >= state["min_drop"]) or (total_drop >= state["min_drop"] and ((open_p - last_p) / open_p) * 100 < state["min_drop"]):
                                alert = (
                                    f"🚨 <b>ПРОЛИВ КОЭФФИЦИЕНТА!</b>\n📌 <b>Триггер:</b> {trigger_reason}\n"
                                    f"🏆 <b>Турнир:</b> {title}\n⚔️ <b>Матч:</b> {home} — {away}\n"
                                    f"🏦 <b>Рынок:</b> {bk_name}\n🎯 <b>Исход:</b> {o_name}\n"
                                    f"📉 <b>От открытия:</b> {open_p:.2f} ➔ {price:.2f} (<b>-{total_drop:.1f}%</b>)\n"
                                    f"⚡ <b>За шаг:</b> {last_p:.2f} ➔ {price:.2f}"
                                )
                                state["history"].append(alert)
                                log_csv([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), bk_name, title, f"{home} - {away}", o_name, f"Open {open_p} -> {price} (-{total_drop:.1f}%)"])
                                if state["owner_id"]:
                                    await bot.send_message(state["owner_id"], alert, parse_mode="HTML")
                            if price != last_p:
                                odds_memory[mem_key]["last"] = price; odds_memory[mem_key]["ts"] = datetime.now().timestamp()
                                memory_changed = True
                        outcomes_line.append(f"{o_name}: <b>{price:.2f}</b>{diff_tag}")
                    if outcomes_line:
                        new_cards.append(f"🏆 <b>{title}</b> ({bk_name})\n⚔️ {home} vs {away}\n💰 {' | '.join(outcomes_line)}")
        if memory_changed:
            save_memory()
        state["odds_cards"] = new_cards
        state["odds_status"] = f"✅ Замер ({datetime.now().strftime('%H:%M:%S')})"

async def fetch_pandascore_data():
    if not PANDASCORE_TOKEN:
        state["api_status"] = "❌ Нет PANDASCORE_TOKEN"
        return
    headers = {"Authorization": f"Bearer {PANDASCORE_TOKEN}", "Accept": "application/json"}
    slug = "" if state["sport_filter"] == "all" else f"/{state['sport_filter']}"
    live_url = f"{PS_API}{slug}/matches/running?per_page=25"
    up_url = f"{PS_API}{slug}/matches/upcoming?per_page=15&sort=begin_at"
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get(live_url, timeout=12) as r_live, session.get(up_url, timeout=12) as r_up:
            if r_live.status != 200:
                state["api_status"] = f"⚠️ Ошибка API: {r_live.status}"
                return
            live_data = await r_live.json()
            up_data = await r_up.json() if r_up.status == 200 else []
            state["api_status"] = "✅ Подключено (1000 req/h)"
            state["last_check"] = datetime.now().strftime("%H:%M:%S")
            live_cards = []
            pause_triggered = False
            for m in live_data:
                m_id = m["id"]
                status = m.get("status", "running")
                game = m.get("videogame", {}).get("name", "Esports")
                league = m.get("league", {}).get("name", "")
                opps = m.get("opponents", [])
                t1 = opps[0]["opponent"]["name"] if len(opps) > 0 else "TBD"
                t2 = opps[1]["opponent"]["name"] if len(opps) > 1 else "TBD"
                res = m.get("results", [])
                score_str = f"{res[0]['score']}:{res[1]['score']}" if len(res) >= 2 else "0:0"
                if m_id in match_memory:
                    prev_st = match_memory[m_id]["status"]
                    if prev_st != status and status in ["paused", "running"]:
                        pause_triggered = True
                        ev_text = "⏸ МАТЧ НА ПАУЗЕ" if status == "paused" else "▶️ ИГРА ВОЗОБНОВЛЕНА ПОСЛЕ ПАУЗЫ"
                        t_mark = "🔥 " if is_target_league(league) else ""
                        alert = f"🚨 {t_mark}<b>СМЕНА СТАТУСА В ЭФИРЕ</b>\n{ev_text}\n🎮 <b>Игра:</b> {game} | <i>{league}</i>\n⚔️ <b>Матч:</b> {t1} — {t2} ({score_str})"
                        state["history"].append(alert)
                        log_csv([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "PandaScore", league, f"{t1} - {t2}", ev_text, score_str])
                        save_memory()
                        if state["owner_id"]:
                            await bot.send_message(state["owner_id"], alert, parse_mode="HTML")
                match_memory[m_id] = {"status": status, "score": score_str}
                live_cards.append(format_match_card(m, is_live=True))
            state["live_matches"] = live_cards
            state["upcoming_matches"] = [format_match_card(m, is_live=False) for m in up_data[:10]]
            if pause_triggered and PARLAY_API_KEY:
                await check_parlay_odds(trigger_reason="Пауза / возобновление в эфире")

@dp.message(Command("start", "help"))
async def cmd_start(m: types.Message):
    if not is_owner(m.from_user.id):
        return
    if m.text == "/help":
        state["current_view"] = "help"
        await m.answer(render_help_text(), parse_mode="HTML", reply_markup=get_back_kb())
        return
    state["current_view"] = "dashboard"
    await m.answer("⏳ Загрузка модулей v2.0...")
    try:
        await fetch_pandascore_data()
    except Exception as e:
        state["api_status"] = f"❌ Ошибка: {e}"
    await m.answer(render_dashboard_text(), parse_mode="HTML", reply_markup=get_dashboard_kb())

@dp.callback_query()
async def handle_callbacks(call: types.CallbackQuery):
    if not is_owner(call.from_user.id):
        await call.answer("Доступ запрещен", show_alert=True)
        return
    action = call.data
    if action == "toggle":
        state["is_running"] = not state["is_running"]
        await call.answer("Трекер эфира переключен")
    elif action == "toggle_autoodds":
        state["auto_odds"] = not state["auto_odds"]
        await call.answer("Умный авто-замер кэфов переключен")
    elif action.startswith("drop_"):
        state["min_drop"] = float(action.split("_")[1])
        await call.answer(f"Порог сигнала: {state['min_drop']}%")
    elif action.startswith("flt_"):
        state["sport_filter"] = action.replace("flt_", "")
        await call.answer("Фильтр применен")
        try:
            await fetch_pandascore_data()
        except Exception:
            pass
    elif action == "refresh":
        await call.answer("Обновляю эфир...")
        try:
            await fetch_pandascore_data()
        except Exception:
            state["api_status"] = "❌ Сбой сети"
    elif action == "check_odds":
        await call.answer("Замеряю коэффициенты...")
        try:
            await check_parlay_odds(trigger_reason="Ручной замер")
            state["current_view"] = "odds"
        except Exception as e:
            state["odds_status"] = f"❌ Ошибка: {e}"
    elif action == "export_csv":
        if os.path.isfile(CSV_FILE):
            await call.answer("Отправляю файл...")
        else:
            await call.answer("Файл лога пока пуст", show_alert=True)
        return
    elif action.startswith("view_"):
        state["current_view"] = action.replace("view_", "")
        await call.answer()

    if state["current_view"] == "live":
        txt = "🔴 <b>МАТЧИ В ПРЯМОМ ЭФИРЕ (LIVE)</b>\n━━━━━━━━━━━━━━━━━━━━\n\n" + ("\n\n".join(state["live_matches"][:10]) if state["live_matches"] else "Нет активных игр.")
        kb = get_back_kb()
    elif state["current_view"] == "upcoming":
        txt = "⏳ <b>БЛИЖАЙШИЕ МАТЧИ (UTC+4)</b>\n━━━━━━━━━━━━━━━━━━━━\n\n" + ("\n\n".join(state["upcoming_matches"][:10]) if state["upcoming_matches"] else "Список пуст.")
        kb = get_back_kb()
    elif state["current_view"] == "odds":
        txt = "💰 <b>ЛИНИЯ И ДВИЖЕНИЕ ОТ ОТКРЫТИЯ</b>\n━━━━━━━━━━━━━━━━━━━━\n\n" + ("\n\n".join(state["odds_cards"][:10]) if state["odds_cards"] else "Нет открытых коэффициентов в данный момент.")
        kb = get_back_kb()
    elif state["current_view"] == "history":
        txt = "📋 <b>ЖУРНАЛ ПРОЛИВОВ И ПАУЗ</b>\n━━━━━━━━━━━━━━━━━━━━\n\n" + ("\n\n".join(state["history"][-5:]) if state["history"] else "Аномалий пока не зафиксировано.")
        kb = get_back_kb()
    elif state["current_view"] == "help":
        txt, kb = render_help_text(), get_back_kb()
    else:
        txt, kb = render_dashboard_text(), get_dashboard_kb()

    try:
        await call.message.edit_text(txt, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass

async def background_worker():
    tick = 0
    while True:
        if state["is_running"]:
            try:
                await fetch_pandascore_data()
            except Exception as e:
                state["api_status"] = "❌ Ошибка сети"
                print(f"Ошибка PandaScore: {e}")

        tick += 1
        if state["auto_odds"] and tick >= 12:
            tick = 0
            if len(state["live_matches"]) > 0 and PARLAY_API_KEY:
                try:
                    await check_parlay_odds(trigger_reason="Умный авто-замер (LIVE)")
                except Exception as e:
                    print(f"Ошибка авто-замера кэфов: {e}")

        await asyncio.sleep(15)




async def main():
    load_memory()
    print("Esports Monitor v2.0 запущен! Автоочистка памяти (7 дней) активна.")
    asyncio.create_task(background_worker())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
