#!/usr/bin/env python3
"""ดึงข่าว/งานที่เกี่ยวกับกาญจนบุรีจาก RSS แล้วเขียน events-pending.json

- ใช้เฉพาะไลบรารีมาตรฐานของ Python (ไม่ต้องติดตั้งอะไรเพิ่ม)
- ไม่ใช้ AI ไม่ใช้โทเคน ไม่ต้องมีคีย์
- ผลลัพธ์เป็น "รายการรอตรวจ" เท่านั้น เจ้าหน้าที่ต้องกดอนุมัติใน #admin ก่อนหุ่นจะประกาศ
- ถ้าทุกแหล่งดึงไม่สำเร็จ จะไม่เขียนทับไฟล์เดิม
"""
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

OUT = os.environ.get("EVENTS_OUT", "events-pending.json")
UA = "Mozilla/5.0 (compatible; HedkhonEventsBot/1.0)"
TODAY = dt.date.fromisoformat(os.environ["EVENTS_TODAY"]) if os.environ.get("EVENTS_TODAY") else dt.date.today()
MAX_AGE_DAYS = 45   # ข่าวที่ไม่มีวันที่จัดงาน จะเก็บไว้ถ้าประกาศไม่เกินกี่วัน
MAX_ITEMS = 60

# แหล่งข่าว: (ชื่อที่แสดง, URL) แก้/เพิ่มได้ที่นี่ หรือกำหนด EVENTS_FEEDS="ชื่อ|url;ชื่อ|url"
def _gnews(q):
    return "https://news.google.com/rss/search?q=" + urllib.parse.quote(q) + "&hl=th&gl=TH&ceid=TH:th"

FEEDS = [
    ("TAT News", "https://www.tatnews.org/feed/"),
    ("ข่าวกาญจนบุรี: งาน/เทศกาล", _gnews("กาญจนบุรี งาน เทศกาล when:30d")),
    ("ข่าวกาญจนบุรี: กิจกรรมท่องเที่ยว", _gnews("กาญจนบุรี กิจกรรม ท่องเที่ยว ททท. when:30d")),
]
if os.environ.get("EVENTS_FEEDS"):
    FEEDS = [tuple(x.split("|", 1)) for x in os.environ["EVENTS_FEEDS"].split(";") if "|" in x]

# ต้องมีคำใดคำหนึ่งในกลุ่มนี้ (พื้นที่) และคำในกลุ่มงาน
PLACE = re.compile(r"กาญจนบุรี|กาญจน์|Kanchanaburi|River Kwai|แม่น้ำแคว|ไทรโยค|สังขละ|ทองผาภูมิ|เอราวัณ|Erawan|Sai Yok|Hellfire|ช่องเขาขาด|เขื่อนศรีนครินทร์|ท่าม่วง|ท่ามะกา|บ่อพลอย|ด่านมะขามเตี้ย|เลาขวัญ|หนองปรือ|ศรีสวัสดิ์|สังขละบุรี", re.I)
EVENT = re.compile(r"งาน|เทศกาล|ประเพณี|มหกรรม|คอนเสิร์ต|แข่งขัน|วิ่ง|มาราธอน|ลอยกระทง|สงกรานต์|festival|fair|event|marathon|ceremony|concert|show|week|run\b", re.I)

TH_MONTHS = {"มกราคม": 1, "กุมภาพันธ์": 2, "มีนาคม": 3, "เมษายน": 4, "พฤษภาคม": 5, "มิถุนายน": 6, "กรกฎาคม": 7, "สิงหาคม": 8,
             "กันยายน": 9, "ตุลาคม": 10, "พฤศจิกายน": 11, "ธันวาคม": 12,
             "ม.ค.": 1, "ก.พ.": 2, "มี.ค.": 3, "เม.ย.": 4, "พ.ค.": 5, "มิ.ย.": 6, "ก.ค.": 7, "ส.ค.": 8, "ก.ย.": 9, "ต.ค.": 10, "พ.ย.": 11, "ธ.ค.": 12}
EN_MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
EN_MONTHS.update({k[:3]: v for k, v in list(EN_MONTHS.items())})

TH_M = "|".join(sorted((re.escape(k) for k in TH_MONTHS), key=len, reverse=True))
EN_M = "|".join(sorted((re.escape(k) for k in EN_MONTHS), key=len, reverse=True))


def _year(y):
    y = int(y)
    if y < 100:
        y += 2500 if y > 50 else 2000
    return y - 543 if y > 2400 else y


def _d(y, m, d):
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def find_dates(text):
    """หาช่วงวันที่จัดงานจากข้อความ คืน (from,to) เป็น date หรือ (None,None)"""
    t = re.sub(r"\s+", " ", text)
    pats = []
    # ไทย: 27 พฤศจิกายน - 7 ธันวาคม 2569 / 27 พ.ย. – 7 ธ.ค. 69
    for m in re.finditer(r"(\d{1,2})\s*(%s)\s*(?:(\d{2,4}))?\s*(?:-|–|—|ถึง|จนถึง)\s*(\d{1,2})\s*(%s)\s*(\d{2,4})" % (TH_M, TH_M), t):
        d1, m1, y1, d2, m2, y2 = m.groups()
        y2 = _year(y2); y1 = _year(y1) if y1 else (y2 if TH_MONTHS[m1] <= TH_MONTHS[m2] else y2 - 1)
        pats.append((_d(y1, TH_MONTHS[m1], int(d1)), _d(y2, TH_MONTHS[m2], int(d2))))
    # ไทย: 14-16 เมษายน 2569
    for m in re.finditer(r"(\d{1,2})\s*(?:-|–|—|ถึง)\s*(\d{1,2})\s*(%s)\s*(\d{2,4})" % TH_M, t):
        d1, d2, mo, y = m.groups(); y = _year(y)
        pats.append((_d(y, TH_MONTHS[mo], int(d1)), _d(y, TH_MONTHS[mo], int(d2))))
    # ไทย: วันเดียว 14 กุมภาพันธ์ 2569
    for m in re.finditer(r"(\d{1,2})\s*(%s)\s*(\d{2,4})" % TH_M, t):
        d1, mo, y = m.groups(); y = _year(y)
        x = _d(y, TH_MONTHS[mo], int(d1)); pats.append((x, x))
    # อังกฤษ: 27 November – 7 December 2026 / 13-14 April 2026
    for m in re.finditer(r"(\d{1,2})\s*(%s)?\s*(?:-|–|—|to)\s*(\d{1,2})\s*(%s)\s*(\d{4})" % (EN_M, EN_M), t, re.I):
        d1, m1, d2, m2, y = m.groups(); y = int(y)
        m2n = EN_MONTHS[m2.lower()]; m1n = EN_MONTHS[m1.lower()] if m1 else m2n
        pats.append((_d(y, m1n, int(d1)), _d(y, m2n, int(d2))))
    # อังกฤษ: April 13-14, 2026
    for m in re.finditer(r"(%s)\s*(\d{1,2})\s*(?:-|–|—|to)\s*(\d{1,2}),?\s*(\d{4})" % EN_M, t, re.I):
        mo, d1, d2, y = m.groups(); y = int(y); n = EN_MONTHS[mo.lower()]
        pats.append((_d(y, n, int(d1)), _d(y, n, int(d2))))
    # อังกฤษ: วันเดียว 14 February 2026 / February 14, 2026
    for m in re.finditer(r"(\d{1,2})\s*(%s)\s*,?\s*(\d{4})" % EN_M, t, re.I):
        d1, mo, y = m.groups(); x = _d(int(y), EN_MONTHS[mo.lower()], int(d1)); pats.append((x, x))
    for m in re.finditer(r"(%s)\s*(\d{1,2}),?\s*(\d{4})" % EN_M, t, re.I):
        mo, d1, y = m.groups(); x = _d(int(y), EN_MONTHS[mo.lower()], int(d1)); pats.append((x, x))
    pats = [(a, b) for a, b in pats if a and b and a <= b and (b - a).days <= 60]
    if not pats:
        return None, None
    # เลือกช่วงที่กว้างที่สุด (มักเป็นช่วงของงานทั้งหมด)
    a, b = max(pats, key=lambda p: ((p[1] - p[0]).days, p[1]))
    return a, b


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"The post .* appeared first on .*", "", s)
    return re.sub(r"\s+", " ", s).strip()


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse(xml_bytes, source):
    root = ET.fromstring(xml_bytes)
    items = []
    for it in root.iter():
        if local(it.tag) not in ("item", "entry"):
            continue
        d = {}
        for c in it:
            k = local(c.tag)
            if k == "link":
                d["link"] = (c.attrib.get("href") or c.text or "").strip()
            elif k in ("title", "description", "summary", "pubDate", "published", "updated", "guid", "id"):
                d.setdefault(k, (c.text or "").strip())
        pub = d.get("pubDate") or d.get("published") or d.get("updated") or ""
        try:
            pd = email.utils.parsedate_to_datetime(pub).date()
        except Exception:
            try:
                pd = dt.date.fromisoformat(pub[:10])
            except Exception:
                pd = None
        title = clean(d.get("title", ""))
        summ = clean(d.get("description") or d.get("summary") or "")
        # Google News: description มักซ้ำกับหัวข้อ
        if summ.startswith(title[:30]):
            summ = ""
        if title and d.get("link"):
            items.append({"title": title, "summary": summ[:300], "link": d["link"], "pub": pd, "source": source})
    return items


def main():
    all_items, ok = [], 0
    for name, url in FEEDS:
        try:
            got = parse(fetch(url), name)
            ok += 1
            print(f"[ok] {name}: {len(got)} รายการ")
            all_items += got
        except Exception as e:  # แหล่งใดแหล่งหนึ่งล้มได้ ไม่ให้ล้มทั้งหมด
            print(f"[fail] {name}: {e}", file=sys.stderr)
    if not ok:
        print("ดึงไม่ได้สักแหล่ง: ไม่เขียนทับไฟล์เดิม", file=sys.stderr)
        return 0

    out, seen = [], set()
    for it in all_items:
        text = it["title"] + " " + it["summary"]
        if not (PLACE.search(text) and EVENT.search(text)):
            continue
        a, b = find_dates(text)
        if b and b < TODAY:            # งานจบไปแล้ว
            continue
        if not b and it["pub"] and (TODAY - it["pub"]).days > MAX_AGE_DAYS:
            continue
        key = re.sub(r"\W+", "", it["title"].lower())[:60]
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "id": hashlib.sha1(it["link"].encode()).hexdigest()[:10],
            "title": it["title"],
            "summary": it["summary"],
            "from": a.isoformat() if a else "",
            "to": b.isoformat() if b else "",
            "dateFound": bool(b),
            "link": it["link"],
            "source": it["source"],
            "pub": it["pub"].isoformat() if it["pub"] else "",
        })
    out.sort(key=lambda x: (not x["dateFound"], x["from"] or "9999", x["pub"]), reverse=False)
    out = out[:MAX_ITEMS]
    data = {"updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "sourcesOk": ok, "sourcesTotal": len(FEEDS), "items": out}
    # เขียนเฉพาะเมื่อเนื้อหาเปลี่ยน (ลด commit ที่ไม่จำเป็น)
    try:
        old = json.load(open(OUT, encoding="utf-8"))
        if old.get("items") == out:
            print("ไม่มีรายการเปลี่ยน")
            return 0
    except Exception:
        pass
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f"เขียน {OUT}: {len(out)} รายการ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
