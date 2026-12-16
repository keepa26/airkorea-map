#!/usr/bin/env python3
"""에어코리아 대기질 예보 + 실시간 측정값을 받아 data/airkorea.json 으로 저장합니다.

사용법:
  export AIRKOREA_KEY='공공데이터포털 일반 인증키(Decoding)'
  python3 fetch_airkorea.py            # data/airkorea.json 생성
  python3 fetch_airkorea.py --mock mock_dir   # 키 없이 저장된 응답(JSON)으로 테스트

외부 패키지 없이 표준 라이브러리만 씁니다.
"""
import json, os, sys, re, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

BASE = "https://apis.data.go.kr/B552584/ArpltnInforInqireSvc/"
STN_BASE = "https://apis.data.go.kr/B552584/MsrstnInfoInqireSvc/"
KST = timezone(timedelta(hours=9))

# 예보(informGrade)에 쓰이는 이름 → 사이트의 19개 권역 이름
ALIAS = {"영동": "강원영동", "영서": "강원영서"}
REGIONS = ["서울", "인천", "경기북부", "경기남부", "강원영서", "강원영동", "충북", "충남", "대전", "세종",
           "전북", "전남", "광주", "경북", "대구", "경남", "울산", "부산", "제주"]
# 실시간 측정(sidoName) → 권역. 경기·강원은 측정소 주소 없이는 남북/영동영서를 가를 수 없어 같은 평균을 씁니다.
SIDO_TO_REGIONS = {"경기": ["경기북부", "경기남부"], "강원": ["강원영서", "강원영동"], "전남광주": ["전남", "광주"]}
GRADE = {"좋음": 1, "보통": 2, "나쁨": 3, "매우나쁨": 4}


def call(op, params, mock=None, base=BASE, fatal=True):
    if mock:  # 테스트: mock_dir/<op>.json
        with open(os.path.join(mock, op + ".json"), encoding="utf-8") as f:
            return json.load(f)
    key = os.environ.get("AIRKOREA_KEY")
    if not key:
        sys.exit("AIRKOREA_KEY 환경변수가 없습니다.")
    q = urllib.parse.urlencode({**params, "serviceKey": key, "returnType": "json"})
    raw = None
    for attempt in range(1, 4):  # 서버가 느릴 때를 대비해 최대 3번, 각 90초까지 기다림
        for b in (base, base.replace("https://", "http://")):
            try:
                print(f"{op} 요청 중... ({attempt}번째, {b.split(':')[0]})", flush=True)
                with urllib.request.urlopen(b + op + "?" + q, timeout=90) as r:
                    raw = r.read().decode("utf-8")
                break
            except (TimeoutError, urllib.error.URLError, OSError) as e:
                print(f"  응답 없음: {e}", flush=True)
        if raw is not None:
            break
        time.sleep(10)
    if raw is None:
        if not fatal:
            print(f"{op}: 응답 없음(건너뜀)", file=sys.stderr)
            return None
        sys.exit(f"{op}: 서버가 3번 모두 응답하지 않았습니다. 잠시 후 다시 실행하거나, 인증키가 활성화됐는지 확인하세요.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:  # 키 오류 등은 XML 로 옴
        if not fatal:
            print(f"{op}: JSON 이 아닌 응답(건너뜀)\n{raw[:300]}", file=sys.stderr)
            return None
        sys.exit(f"{op}: JSON 이 아닌 응답\n{raw[:500]}")
    head = data["response"]["header"]
    if head.get("resultCode") != "00":
        if not fatal:
            print(f"{op}: {head}(건너뜀)", file=sys.stderr)
            return None
        sys.exit(f"{op}: {head}")
    return data


def items(data):
    it = data["response"]["body"].get("items") or []
    return it if isinstance(it, list) else it.get("item", [])


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):  # "-" 또는 빈 값
        return None


def issued_at(s):
    """'2020-11-13 11시 발표' → datetime"""
    m = re.match(r"(\d{4}-\d{2}-\d{2})\s*(\d{1,2})시", s or "")
    return datetime.strptime(f"{m[1]} {m[2]}", "%Y-%m-%d %H") if m else datetime.min


def parse_grades(text):
    out = {}
    for part in (text or "").split(","):
        if ":" not in part:
            continue
        name, g = (x.strip() for x in part.split(":", 1))
        name = ALIAS.get(name, name)
        if g in GRADE:
            out[name] = g
    return out


def forecast(mock):
    today = datetime.now(KST).strftime("%Y-%m-%d")
    rows = items(call("getMinuDustFrcstDspth", {"searchDate": today, "numOfRows": 100, "pageNo": 1}, mock))
    # 같은 (물질, 예보일) 중 가장 최근 발표만 남김
    best = {}
    for r in rows:
        code = r.get("informCode")
        if code not in ("PM10", "PM25"):
            continue
        k = (code, r.get("informData"))
        if k not in best or issued_at(r.get("dataTime")) > issued_at(best[k].get("dataTime")):
            best[k] = r
    out = {"PM10": {}, "PM25": {}}
    for (code, day), r in sorted(best.items(), key=lambda x: x[0][1] or ""):
        out[code][day] = {
            "issued": r.get("dataTime"),
            "grades": parse_grades(r.get("informGrade")),
            "overall": (r.get("informOverall") or "").strip(),
            "cause": (r.get("informCause") or "").strip(),
        }
    return out


def realtime(mock):
    rows = items(call("getCtprvnRltmMesureDnsty",
                      {"sidoName": "전국", "numOfRows": 1000, "pageNo": 1, "ver": "1.3"}, mock))
    acc, stations, latest = {}, [], ""
    for r in rows:
        sido = r.get("sidoName", "")
        p10, p25 = num(r.get("pm10Value")), num(r.get("pm25Value"))
        latest = max(latest, r.get("dataTime") or "")
        stations.append({"sido": sido, "name": r.get("stationName"), "pm10": p10, "pm25": p25})
        for reg in SIDO_TO_REGIONS.get(sido, [sido]):
            a = acc.setdefault(reg, {"pm10": [], "pm25": []})
            if p10 is not None: a["pm10"].append(p10)
            if p25 is not None: a["pm25"].append(p25)
    avg = lambda v: round(sum(v) / len(v)) if v else None
    regions = {k: {"pm10": avg(v["pm10"]), "pm25": avg(v["pm25"]), "n": max(len(v["pm10"]), len(v["pm25"]))}
               for k, v in acc.items()}
    return {"time": latest, "regions": regions, "stations": stations}


MODEL_PTS = [("서울",37.5665,126.978),("인천",37.456,126.705),("경기북부",37.738,127.034),("경기남부",37.263,127.029),
    ("강원영서",37.881,127.73),("강원영동",37.752,128.876),("충북",36.642,127.489),("충남",36.815,127.114),
    ("대전",36.351,127.385),("세종",36.48,127.289),("전북",35.824,127.148),("전남",34.816,126.463),
    ("광주",35.16,126.852),("경북",36.568,128.729),("대구",35.871,128.601),("경남",35.228,128.681),
    ("울산",35.539,129.311),("부산",35.18,129.076),("제주",33.499,126.531)]


def model():
    """Open-Meteo(CAMS) 5일 시간별 예측. 실패해도 전체 작업은 계속합니다."""
    q = urllib.parse.urlencode({
        "latitude": ",".join(str(p[1]) for p in MODEL_PTS),
        "longitude": ",".join(str(p[2]) for p in MODEL_PTS),
        "hourly": "pm10,pm2_5", "timezone": "Asia/Seoul", "forecast_days": 5})
    try:
        with urllib.request.urlopen("https://air-quality-api.open-meteo.com/v1/air-quality?" + q, timeout=60) as r:
            a = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print("모델 데이터 실패(건너뜀):", e, file=sys.stderr)
        return None
    a = a if isinstance(a, list) else [a]
    rnd = lambda xs: [None if v is None else round(v) for v in xs]
    h = a[0]["hourly"]
    return {"t0": h["time"][0], "n": len(h["time"]),
            "r": {p[0]: [rnd(a[i]["hourly"]["pm10"]), rnd(a[i]["hourly"]["pm2_5"])] for i, p in enumerate(MODEL_PTS)}}


def stations(mock):
    """측정소 이름·주소·위경도. 측정소정보 API 활용신청이 필요하며, 실패해도 전체 작업은 계속합니다."""
    data = call("getMsrstnList", {"numOfRows": 1000, "pageNo": 1, "ver": "1.1"}, mock, STN_BASE, fatal=False)
    if not data:
        return None
    out = []
    for r in items(data):
        x, y = num(r.get("dmX")), num(r.get("dmY"))
        if x is None or y is None:
            continue
        lon, lat = (x, y) if x > y else (y, x)  # 버전에 따라 순서가 바뀌므로 큰 값을 경도로
        out.append([r.get("stationName"), (r.get("addr") or "").strip(), round(lon, 5), round(lat, 5)])
    return out or None


def main():
    mock = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--mock" else None
    out = {
        "fetched": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "source": "한국환경공단 에어코리아",
        "forecast": forecast(mock),
        "realtime": realtime(mock),
    }
    missing = [r for r in REGIONS if r not in out["realtime"]["regions"]]
    if missing:
        print("실시간 측정값이 없는 권역:", ", ".join(missing), file=sys.stderr)
    os.makedirs("data", exist_ok=True)
    with open("data/airkorea.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    st = stations(mock)
    if st:
        with open("data/stations.json", "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, separators=(",", ":"))
        print("저장: data/stations.json |", len(st), "곳")
    m = None if mock else model()
    if m:
        with open("data/model.json", "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, separators=(",", ":"))
        print("저장: data/model.json")
    n = {c: list(v) for c, v in out["forecast"].items()}
    print("저장: data/airkorea.json | 예보일:", n, "| 측정소", len(out["realtime"]["stations"]), "곳")


if __name__ == "__main__":
    main()
