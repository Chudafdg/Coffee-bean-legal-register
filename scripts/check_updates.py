import json
import os
import time
import re
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

GEMINI_API_KEY = os.environ["GOOGLE_AI_KEY"]
GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"

DATA_FILE = "data/regulations.json"
TH_TZ = timezone(timedelta(hours=7))  # ใช้วันที่ตามเวลาไทย ไม่ใช่ UTC


class QuotaExhausted(Exception):
    """โควตารายวันของ Gemini หมด — ลองซ้ำก็ไม่หาย"""


QUOTA_DEAD = {"flag": False}


def describe_429(body):
    """สรุปสาเหตุ 429 จากที่ Google ส่งกลับ (เฉพาะข้อความและชื่อโควตา)"""
    msg, ids = "", []
    try:
        err = json.loads(body).get("error", {})
        msg = str(err.get("message", ""))[:160]
        for d in err.get("details", []) or []:
            for v in d.get("violations", []) or []:
                qid = v.get("quotaId")
                if qid:
                    ids.append(f"{qid} (limit {v.get('quotaValue', '?')})")
    except Exception:
        msg = str(body)[:160]
    return msg, ids


def today_th():
    return datetime.now(TH_TZ).date()


# "known" = สิ่งที่เรารู้แล้ว ณ วันที่ตรวจสอบเอกสารด้วยตัวเอง (1 ธ.ค. 2569)
# Gemini ต้องรายงานเฉพาะสิ่งที่ "ใหม่กว่า" known เท่านั้น
SOURCES = [
    {
        "id": "มกษ_5700",
        "name": "มกษ. 5700 เมล็ดกาแฟโรบัสตา",
        "known": "มกษ. 5700-2561 เมล็ดกาแฟโรบัสตา (ประกาศในราชกิจจานุเบกษา 14 พ.ย. 2561 แทนที่ มกษ. 5700-2552)",
        "check_prompt": "ค้นใน ratchakitcha.soc.go.th และ acfs.go.th ว่ามีมาตรฐานสินค้าเกษตร เมล็ดกาแฟโรบัสตา (มกษ. 5700) ฉบับที่ใหม่กว่า มกษ. 5700-2561 หรือมีประกาศแก้ไข/ยกเลิก/เพิ่มเติมมาตรฐานนี้หรือไม่ (ไม่นับ มกษ. 5701 ซึ่งเป็นกาแฟอะราบิกา และไม่นับมาตรฐานกาแฟคั่ว)",
    },
    {
        "id": "สธ_สารพิษ",
        "name": "ประกาศ สธ. อาหารที่มีสารพิษตกค้าง",
        "known": "ประกาศ สธ. ฉบับที่ 460 พ.ศ. 2568 เรื่อง อาหารที่มีสารพิษตกค้าง (ฉบับที่เลขน้อยกว่า 460 ถือว่าเก่ากว่า)",
        "check_prompt": "ค้นใน food.fda.moph.go.th และราชกิจจานุเบกษา ว่ามีประกาศกระทรวงสาธารณสุข เรื่อง อาหารที่มีสารพิษตกค้าง ที่เลขฉบับมากกว่า 460 (ออกหลังฉบับที่ 460) หรือไม่ ไม่นับประกาศเรื่องอื่น เช่น น้ำแร่ แยม จุลินทรีย์",
    },
    {
        "id": "สธ_สารปนเปื้อน",
        "name": "ประกาศ สธ. มาตรฐานอาหารที่มีสารปนเปื้อน",
        "known": "ประกาศ สธ. ฉบับที่ 414 พ.ศ. 2563 เรื่อง มาตรฐานอาหารที่มีสารปนเปื้อน (ราชกิจจานุเบกษา 20 พ.ค. 2563)",
        "check_prompt": "ค้นใน food.fda.moph.go.th และราชกิจจานุเบกษา ว่ามีประกาศกระทรวงสาธารณสุข เรื่อง มาตรฐานอาหารที่มีสารปนเปื้อน ที่ออกหลังฉบับที่ 414 พ.ศ. 2563 (เช่น ฉบับแก้ไข หรือ ฉบับที่ 2) หรือไม่",
    },
    {
        "id": "codex_cxc69",
        "name": "Codex CXC 69-2009 (OTA ในกาแฟ)",
        "known": "CXC 69-2009 Code of Practice for the Prevention and Reduction of Ochratoxin A Contamination in Coffee (adopted 2009; no later revision known)",
        "check_prompt": "Search codex.fao.org and fao.org: has CXC 69-2009 (coffee ochratoxin A code of practice) been revised, amended or replaced after 2009, or does CCCF have a work item to revise it?",
    },
    {
        "id": "codex_stan193",
        "name": "Codex STAN 193 (สารปนเปื้อน)",
        "known": "CXS 193-1995 is amended regularly; amendments through 2022 are known. No ochratoxin A maximum level for coffee is known.",
        "check_prompt": "Search for any amendment of Codex STAN 193-1995 (GSCTFF) adopted after 2022 that sets or changes a maximum level applying to coffee or coffee beans (for example ochratoxin A, aflatoxins, lead, cadmium). Ignore changes that only concern other foods.",
    },
    {
        "id": "codex_cxl",
        "name": "Codex MRL เมล็ดกาแฟ (SB 0716)",
        "known": "Codex pesticide MRL table for coffee beans (SB 0716), checked 1 Dec 2026: 53 substances, newest entry pydiflumetofen 0.2 mg/kg (year 2025). Tiafenacil and carbendazim are not listed.",
        "check_prompt": "Search for JMPR or Codex Alimentarius Commission decisions that propose, adopt, revise or revoke an MRL for coffee beans (SB 0716) newer than the 2025 adoption of pydiflumetofen, for example JMPR 2025/2026 recommendations or CAC 2026 adoptions.",
    },
]

SYSTEM_PROMPT = """คุณตรวจว่ามีเอกสารที่ "ใหม่กว่า" สิ่งที่เรารู้แล้วหรือไม่ โดยใช้การค้นหาเว็บจริง
ตอบเป็น JSON เท่านั้น ไม่มี markdown ไม่มีข้อความอื่น
รูปแบบ: {"newer_found": true/false, "new_item": "ชื่อ/เลขที่/วันที่ของเอกสารที่ใหม่กว่า (เว้นว่างถ้าไม่พบ)", "evidence_url": "URL หลักฐาน หรือ เว้นว่าง", "detail": "สรุปภาษาไทย 1-2 ประโยค"}
กติกา:
- newer_found=true เฉพาะเมื่อพบเอกสารที่ออกหลัง 'สิ่งที่เรารู้แล้ว' จริง และต้องระบุ new_item
- ถ้าพบแต่ฉบับเดียวกับหรือเก่ากว่าสิ่งที่เรารู้แล้ว หรือไม่เกี่ยวกับเมล็ดกาแฟดิบ ให้ newer_found=false
- ห้ามเดา ถ้าไม่พบหลักฐานให้ตอบ false"""


def call_gemini(prompt, max_retries=3):
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],  # เปิดให้ Gemini ค้นเว็บจริง
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 2048,
            "thinkingConfig": {"thinkingBudget": 0}
        }
    }).encode("utf-8")

    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(
                GEMINI_URL, data=payload,
                headers={"Content-Type": "application/json"}, method="POST"
            )
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                cand = data["candidates"][0]
                text = "".join(p.get("text", "") for p in cand["content"]["parts"]).strip()
                grounded = bool(cand.get("groundingMetadata"))  # True = ค้นเว็บจริง
                return text, grounded

        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            if e.code == 429:
                msg, ids = describe_429(err_body)
                print(f"  ⚠ 429: {msg} | {', '.join(ids) if ids else 'ไม่ระบุ quotaId'}")
                if any("PerDay" in i for i in ids) or "per day" in msg.lower():
                    raise QuotaExhausted("โควตารายวันของ Gemini หมด (429) " + (ids[0] if ids else ""))
                wait = 60 * (attempt + 1)
                print(f"  ⚠ Rate limit 429 attempt {attempt+1}/{max_retries} — พัก {wait}s...")
                if attempt < max_retries - 1:
                    time.sleep(wait)
                else:
                    raise
            else:
                print(f"  ⚠ HTTP {e.code}: {err_body[:100]}")
                if attempt < max_retries - 1:
                    time.sleep(15 * (attempt + 1))
                else:
                    raise

        except Exception as e:
            print(f"  ⚠ Error attempt {attempt+1}/{max_retries}: {str(e)[:100]}")
            if attempt < max_retries - 1:
                time.sleep(10 * (attempt + 1))
            else:
                raise


def signature(item_text):
    """ลายเซ็นของสิ่งที่พบ (ตัวเลขเลขที่/ปี) ไว้เช็คว่าเคยรายงานแล้วหรือยัง"""
    nums = sorted(set(re.findall(r"\d+", item_text or "")))
    if nums:
        return ",".join(nums)
    return (item_text or "").strip().lower()[:60]


def error_result(detail, searched=False):
    return {"status": "error", "updated": False, "detail": detail, "version": "error",
            "searched": searched, "new_item": "", "evidence_url": ""}


def check_source(source):
    prompt = (f"{SYSTEM_PROMPT}\n\n"
              f"สิ่งที่เรารู้แล้ว (ไม่ต้องรายงานซ้ำ): {source['known']}\n\n"
              f"คำถาม: {source['check_prompt']}")
    if QUOTA_DEAD["flag"]:
        return error_result("ข้าม: โควตารายวันของ Gemini หมดแล้ว (ดูสาเหตุที่รายการแรกที่ error)")
    try:
        text, grounded = call_gemini(prompt)
    except QuotaExhausted as e:
        QUOTA_DEAD["flag"] = True
        return error_result(str(e)[:160])
    except Exception as e:
        return error_result(f"ไม่สามารถตรวจสอบได้: {str(e)[:80]}")

    text = re.sub(r"```(?:json)?", "", text).strip()
    match = re.search(r"\{[^{}]+\}", text, re.DOTALL)
    if not match:
        return error_result(f"อ่านคำตอบไม่ได้ (ไม่ใช่ JSON): {text[:60]}", grounded)
    try:
        obj = json.loads(match.group())
    except json.JSONDecodeError:
        return error_result(f"อ่านคำตอบไม่ได้ (JSON ไม่สมบูรณ์): {text[:60]}", grounded)

    if not grounded:
        # Gemini ตอบจากความจำ ไม่ได้ค้นเว็บ -> เชื่อถือไม่ได้ ห้ามนับเป็น "ไม่พบฉบับใหม่"
        return error_result("Gemini ตอบโดยไม่ได้ค้นเว็บ (ผลไม่น่าเชื่อถือ)", False)

    newer = str(obj.get("newer_found")).strip().lower() == "true"
    new_item = str(obj.get("new_item") or "").strip()
    evidence = str(obj.get("evidence_url") or "").strip()
    detail = str(obj.get("detail") or "").strip() or "ตรวจสอบเรียบร้อย"
    if newer and not new_item:
        newer = False
        detail += " (ไม่ระบุเอกสารที่ใหม่กว่า จึงไม่นับ)"

    return {"status": "found" if newer else "none", "updated": False, "detail": detail,
            "version": "", "searched": True,
            "new_item": new_item if newer else "", "evidence_url": evidence if newer else ""}


def check_regulations():
    QUOTA_DEAD["flag"] = False
    today = str(today_th())
    print(f"เริ่มตรวจสอบวันที่: {today} | Model: {GEMINI_MODEL}")
    print("=" * 50)

    # โหลดผลเดิม (changelog + รายการที่เคยรายงานแล้ว)
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            existing = json.load(f)
    except Exception:
        existing = {}
    changelog = existing.get("changelog", [])
    reported = existing.get("reported", {})

    results = []
    for i, source in enumerate(SOURCES):
        print(f"\n[{i+1}/{len(SOURCES)}] {source['name']}")
        result = check_source(source)

        if result["status"] == "found":
            sig = signature(result["new_item"])
            seen = reported.get(source["id"], [])
            if sig in seen:
                result["status"] = "repeat"   # เคยรายงานแล้ว ไม่นับเป็นรายการใหม่
            else:
                result["status"] = "new"
                result["updated"] = True
                seen.append(sig)
                reported[source["id"]] = seen[-50:]

        result["id"] = source["id"]
        result["name"] = source["name"]
        result["known"] = source["known"]
        result["checked_at"] = today
        results.append(result)

        label = {"new": "✅ ควรตรวจสอบ (ใหม่)", "repeat": "↺ พบแล้วก่อนหน้านี้",
                 "none": "✓ ไม่พบฉบับใหม่", "error": "✗ error"}[result["status"]]
        print(f"  {label}: {result.get('new_item') or result.get('detail','')}")

        if i < len(SOURCES) - 1 and not QUOTA_DEAD["flag"]:
            print("  ⏳ พัก 15s ก่อนรายการถัดไป...")
            time.sleep(15)

    new_names = [r["name"] for r in results if r["status"] == "new"]
    error_names = [r["name"] for r in results if r["status"] == "error"]
    repeat_n = sum(1 for r in results if r["status"] == "repeat")
    has_updates = bool(new_names)

    if new_names:
        summary = "พบข้อมูลที่ควรตรวจสอบ: " + ", ".join(new_names)
    elif error_names:
        summary = f"ไม่พบรายการใหม่ (ตรวจไม่สำเร็จ {len(error_names)} รายการ)"
    elif repeat_n:
        summary = f"ไม่พบรายการใหม่ (มี {repeat_n} รายการที่พบแล้วและรอตรวจสอบ)"
    else:
        summary = "ตรวจครบทุกรายการ ไม่พบรายการใหม่"

    entry = {"date": today, "has_updates": has_updates, "summary": summary, "errors": error_names}
    if changelog and changelog[0].get("date") == today:
        changelog[0] = entry          # รันซ้ำวันเดียวกัน แทนที่ ไม่เพิ่มบรรทัดซ้ำ
    else:
        changelog.insert(0, entry)
    changelog = changelog[:20]

    output = {
        "last_checked": today,
        "has_updates": has_updates,
        "update_summary": summary,
        "error_count": len(error_names),
        "sources": results,
        "reported": reported,
        "changelog": changelog,
    }

    os.makedirs("data", exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n{'='*50}")
    print(f"เสร็จ | ใหม่: {len(new_names)} | พบแล้ว: {repeat_n} | Error: {len(error_names)}/{len(SOURCES)}")
    print(f"สรุป: {summary}")


if __name__ == "__main__":
    check_regulations()
