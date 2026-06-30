import csv
import io
import requests
from datetime import datetime, timezone

SHEETS_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1co4aq7EW-mYY4a7__4uSxzRo5r-BadKNfaXNlSvCqeQ"
    "/export?format=csv&gid=1617105789"
)

def load_config():
    r = requests.get(SHEETS_CSV_URL, timeout=10)
    r.raise_for_status()
    r.encoding = "utf-8"
    reader = csv.reader(io.StringIO(r.text))
    config = {}
    for row in reader:
        if len(row) >= 2 and row[0].strip() and row[1].strip():
            config[row[0].strip()] = row[1].strip()
    return config

def amo_get(subdomain, token, path, params=None):
    url = f"https://{subdomain}.amocrm.ru{path}"
    headers = {"Authorization": f"Bearer {token}"}
    r = requests.get(url, headers=headers, params=params, timeout=15)
    if r.status_code == 204:
        return {}
    r.raise_for_status()
    return r.json()

def get_pipeline_ids(subdomain, token):
    data = amo_get(subdomain, token, "/api/v4/leads/pipelines")
    ids = {}
    for p in data.get("_embedded", {}).get("pipelines", []):
        ids[p["name"]] = p["id"]
    return ids

def get_yesterday_range():
    from datetime import timedelta
    today = datetime.now().date()
    yesterday = today - timedelta(days=1)
    # Midnight Moscow time (UTC+3)
    ts_from = int(datetime(yesterday.year, yesterday.month, yesterday.day).timestamp()) - 3 * 3600
    ts_to = ts_from + 86400
    return ts_from, ts_to

def get_diagnosis_count(subdomain, token, ts_from, ts_to):
    status_ids = {83849390, 85522182, 84491934}
    headers = {"Authorization": f"Bearer {token}"}
    page, seen = 1, set()
    while True:
        r = requests.get(
            f"https://{subdomain}.amocrm.ru/api/v4/events",
            headers=headers,
            params={"filter[type]": "lead_status_changed", "filter[created_at][from]": ts_from, "filter[created_at][to]": ts_to, "limit": 50, "page": page},
            timeout=15
        )
        if r.status_code == 204:
            break
        events = r.json().get("_embedded", {}).get("events", [])
        for e in events:
            for a in e.get("value_after", []):
                if a.get("lead_status", {}).get("id") in status_ids:
                    seen.add(e["entity_id"])
        if len(events) < 50:
            break
        page += 1
    return len(seen)

def get_today_ts():
    today = datetime.now().date()
    return int(datetime(today.year, today.month, today.day, tzinfo=timezone.utc).timestamp())

def get_new_leads_count(subdomain, token, pipeline_id, ts_from, ts_to):
    page, count = 1, 0
    while True:
        r = requests.get(
            f"https://{subdomain}.amocrm.ru/api/v4/leads",
            headers={"Authorization": f"Bearer {token}"},
            params={"filter[pipeline_id]": pipeline_id, "filter[created_at][from]": ts_from, "filter[created_at][to]": ts_to, "limit": 50, "page": page},
            timeout=15,
        )
        if r.status_code == 204:
            break
        items = r.json().get("_embedded", {}).get("leads", [])
        count += len(items)
        if len(items) < 50:
            break
        page += 1
    return count

def get_leads_with_tag(subdomain, token, pipeline_id):
    today_ts = get_today_ts()
    leads = []
    page = 1
    while True:
        params = {
            "filter[pipeline_id]": pipeline_id,
            "filter[updated_at][from]": today_ts,
            "with": "tags",
            "limit": 50,
            "page": page,
        }
        data = amo_get(subdomain, token, "/api/v4/leads", params)
        items = data.get("_embedded", {}).get("leads", [])
        if not items:
            break
        for lead in items:
            tags = [t["name"] for t in lead.get("_embedded", {}).get("tags", [])]
            if "NewMessage" in tags:
                leads.append(lead)
        page += 1
        if len(items) < 50:
            break
    return leads, today_ts

def has_message_today(subdomain, token, lead_id, today_ts):
    try:
        r = requests.get(
            f"https://{subdomain}.amocrm.ru/api/v4/talks",
            headers={"Authorization": f"Bearer {token}"},
            params={"filter[entity_id]": lead_id, "filter[entity_type]": "lead"},
            timeout=15,
        )
        if r.status_code != 200:
            return False
        talks = r.json().get("_embedded", {}).get("talks", [])
        if not talks:
            return False
        return talks[0].get("updated_at", 0) >= today_ts
    except Exception:
        return False

def get_last_messages(subdomain, token, lead_id, count=4):
    try:
        data = amo_get(subdomain, token, f"/api/v4/leads/{lead_id}/events", {
            "filter[type]": "incoming_chat_message,outgoing_chat_message",
            "limit": count,
            "order[created_at]": "desc",
        })
        events = data.get("_embedded", {}).get("events", [])
        messages = []
        for e in reversed(events):
            direction = "👤" if "incoming" in e.get("type", "") else "💬"
            text = e.get("value_after", [{}])[0].get("note", {}).get("text", "") if e.get("value_after") else ""
            if text:
                messages.append(f"{direction} {text[:200]}")
        return messages
    except Exception:
        return []

def send_telegram(bot_token, chat_id, text):
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    r = requests.post(url, json={
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }, timeout=10)
    r.raise_for_status()

def main():
    import os
    config = load_config()
    subdomain = os.environ.get("AMOCRM_SUBDOMAIN") or config.get("subdomain")
    token = os.environ.get("AMOCRM_TOKEN") or config.get("Долгосрочный токен")
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN") or config.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or config.get("TELEGRAM_CHAT_ID")

    if not all([subdomain, token, bot_token, chat_id]):
        print("Не все параметры найдены в конфиге")
        return

    pipelines = get_pipeline_ids(subdomain, token)
    insta_id = pipelines.get("Инста")
    tg_id = pipelines.get("Воронка ТГ")

    if not insta_id:
        send_telegram(bot_token, chat_id, "❌ Воронка 'Инста' не найдена в AmoCRM")
        return

    leads, today_ts = get_leads_with_tag(subdomain, token, insta_id)
    yday_from, yday_to = get_yesterday_range()
    new_insta = get_new_leads_count(subdomain, token, insta_id, yday_from, yday_to)
    new_tg = get_new_leads_count(subdomain, token, tg_id, yday_from, yday_to) if tg_id else 0
    diagnosis_count = get_diagnosis_count(subdomain, token, yday_from, yday_to)

    # Оставляем только те, где последнее сообщение именно сегодня
    filtered = [l for l in leads if has_message_today(subdomain, token, l["id"], today_ts)]

    from datetime import timedelta
    yesterday_str = (datetime.now().date() - timedelta(days=1)).strftime("%d.%m.%Y")
    today_str = datetime.now().strftime("%d.%m.%Y")
    header = (
        f"📊 <b>Отчёт — {today_str}</b>\n"
        f"📸 Инста новых за {yesterday_str}: {new_insta}\n"
        f"✈️ ТГ новых за {yesterday_str}: {new_tg}\n"
        f"🩺 Назначена диагностика за {yesterday_str}: {diagnosis_count}\n"
        f"💬 Ответили сегодня (NewMessage): {len(filtered)}"
    )
    send_telegram(bot_token, chat_id, header)

    if not filtered:
        return

    for lead in filtered:
        lead_id = lead["id"]
        name = lead.get("name", "Без названия")
        link = f"https://{subdomain}.amocrm.ru/leads/detail/{lead_id}"
        messages = get_last_messages(subdomain, token, lead_id)

        text = f"🔗 <a href='{link}'>{name}</a>\n"
        if messages:
            text += "\n".join(messages)
        else:
            text += "<i>Сообщений не найдено</i>"

        send_telegram(bot_token, chat_id, text)

if __name__ == "__main__":
    main()
