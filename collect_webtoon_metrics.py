import csv
import glob
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
import requests

# ================= 설정 =================
ORDER_TYPE = "view"        # 'view'(조회순), 'user'(인기순), 'star'(별점순)
TOP_N_PER_DAY = 10         # 요일별 상위 N개만 수집 (전체 수집 시 None 입력)
REQUEST_DELAY = 0.4        # 요청 간 대기 시간(초) - 차단 방지용
# ========================================

KST = timezone(timedelta(hours=9))
os.makedirs("data/daily", exist_ok=True)

WEEKDAY_KEYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
DAY_MAP = {
    "MONDAY": "월", "TUESDAY": "화", "WEDNESDAY": "수",
    "THURSDAY": "목", "FRIDAY": "금", "SATURDAY": "토", "SUNDAY": "일",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://comic.naver.com/webtoon",
}

FIELDNAMES = [
    "titleId", "title", "day", "dayRank", "prevTotalRank",
    "likes", "ratingCount", "comments", "interestDelta",
    "favoriteCount", "latestNo",
]


def load_previous_week_data() -> dict:
    """직전 주간 CSV에서 titleId별 지난주 관심웹툰 수와 회차 번호(latestNo)를 불러옵니다."""
    existing_csvs = sorted(glob.glob("data/webtoon_metrics_*.csv"))
    if not existing_csvs:
        return {}

    prev_map = {}
    with open(existing_csvs[-1], mode="r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                prev_map[str(row["titleId"])] = {
                    "favoriteCount": int(row.get("favoriteCount", 0) or 0),
                    "latestNo": int(row.get("latestNo", 0) or 0),
                }
            except (ValueError, KeyError):
                continue
    return prev_map


def get_title_info(session: requests.Session, title_id: int) -> int:
    url = f"https://comic.naver.com/api/article/list/info?titleId={title_id}"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        return int(res.json().get("favoriteCount", 0))
    except Exception:
        return 0


def get_latest_episode(session: requests.Session, title_id: int) -> tuple[int, int]:
    url = f"https://comic.naver.com/api/article/list?titleId={title_id}&page=1"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        articles = res.json().get("articleList", [])
        if not articles:
            return 0, 0
        latest = articles[0]
        return int(latest.get("no", 0)), int(latest.get("starScoreCount", 0))
    except Exception:
        return 0, 0


def get_episode_likes(session: requests.Session, title_id: int, no: int) -> int:
    if not no:
        return 0
    url = "https://common.like.naver.com/v1/search/contents"
    try:
        res = session.get(url, params={"q": f"COMIC[{title_id}_{no}]"}, timeout=10)
        res.raise_for_status()
        contents = res.json().get("contents", [])
        if contents and contents[0].get("reactions"):
            for r in contents[0]["reactions"]:
                if r.get("reactionType") == "like":
                    return int(r.get("count", 0))
        return 0
    except Exception:
        return 0


def get_episode_comments(session: requests.Session, title_id: int, no: int) -> int:
    if not no:
        return 0
    url = "https://apis.naver.com/commentBox/cbox/web_naver_list_jsonp.json"
    params = {
        "ticket": "comic", "pool": "cbox3", "lang": "ko", "country": "KR",
        "objectId": f"{title_id}_{no}", "pageSize": 1, "page": 1,
    }
    headers = {**HEADERS, "Referer": f"https://comic.naver.com/webtoon/detail?titleId={title_id}&no={no}"}
    try:
        res = session.get(url, params=params, headers=headers, timeout=10)
        res.raise_for_status()
        text = res.text.strip()
        json_str = text[text.find("(") + 1 : text.rfind(")")]
        data = json.loads(json_str)
        return int(data.get("result", {}).get("count", {}).get("total", 0))
    except Exception:
        return 0


def fetch_day_rows(
    session: requests.Session,
    title_list_map: dict,
    eng_day: str,
    prev_data: dict,
) -> list[dict]:
    """특정 요일의 상위 연재작 지표를 수집해 FIELDNAMES 형식의 dict 리스트로 반환합니다."""
    kor_day = DAY_MAP[eng_day]
    webtoons = title_list_map.get(eng_day, [])

    # 휴재작 제외
    active_webtoons = [w for w in webtoons if not w.get("rest", False)]
    if TOP_N_PER_DAY:
        active_webtoons = active_webtoons[:TOP_N_PER_DAY]

    print(f"  [{kor_day}요웹툰 / {eng_day}] {len(active_webtoons)}개 수집 시작...")
    rows = []
    for rank, item in enumerate(active_webtoons, start=1):
        title_id = item.get("titleId")
        title_name = item.get("titleName", "").strip()

        latest_no, rating_count = get_latest_episode(session, title_id)
        prev_info = prev_data.get(str(title_id))

        # 지난주와 회차 번호가 같으면 신규 회차가 없으므로 누적치 혼입 방지를 위해 건너뜀
        if prev_info and latest_no > 0 and prev_info["latestNo"] == latest_no:
            print(f"    - [제외] {title_name}: 이번 주 신규 회차 없음 (회차 {latest_no} 동일)")
            continue

        fav_count = get_title_info(session, title_id)
        likes = get_episode_likes(session, title_id, latest_no)
        comments = get_episode_comments(session, title_id, latest_no)
        time.sleep(REQUEST_DELAY)

        # 관심웹툰은 누적치가 아닌 '1주일 순증가량'만 반영 (첫 주는 기준값이 없으므로 0)
        interest_delta = (fav_count - prev_info["favoriteCount"]) if prev_info else 0

        rows.append({
            "titleId": title_id,
            "title": title_name,
            "day": kor_day,
            "dayRank": rank,
            "prevTotalRank": "",
            "likes": likes,
            "ratingCount": rating_count,
            "comments": comments,
            "interestDelta": interest_delta,
            "favoriteCount": fav_count,
            "latestNo": latest_no,
        })
        print(
            f"    - [{kor_day} #{rank}] {title_name} (회차 {latest_no}): "
            f"좋아요 {likes:,} / 별점 {rating_count:,} / 댓글 {comments:,} / 관심증감 {interest_delta:+,}"
        )

    return rows


def save_csv(path: str, rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, mode="w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)


def update_index_json() -> None:
    """data/index.json을 현재 data/webtoon_metrics_*.csv 목록 기준으로 갱신합니다."""
    os.makedirs("data", exist_ok=True)
    files = sorted(glob.glob("data/webtoon_metrics_*.csv"), reverse=True)
    payload = {
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": [
            {
                "date": os.path.basename(f).replace("webtoon_metrics_", "").replace(".csv", ""),
                "path": f.replace("\\", "/"),
            }
            for f in files
        ],
    }
    with open("data/index.json", mode="w", encoding="utf-8") as out:
        json.dump(payload, out, ensure_ascii=False, indent=2)


def collect_daily():
    """매일 자정(00:00 KST): 방금 지나간 요일의 '이번 주 신규 연재작'만 수집해 data/daily/*.csv에 저장"""
    now_kst = datetime.now(KST)
    target_eng_day = WEEKDAY_KEYS[(now_kst - timedelta(hours=1)).weekday()]

    session = requests.Session()
    session.headers.update(HEADERS)
    prev_data = load_previous_week_data()

    res = session.get(
        "https://comic.naver.com/api/webtoon/titlelist/weekday",
        params={"order": ORDER_TYPE},
        timeout=15,
    )
    res.raise_for_status()
    title_list_map = res.json().get("titleListMap", {})

    print(f"[{now_kst.strftime('%Y-%m-%d %H:%M KST')}] 일간 수집 시작 ({target_eng_day})")
    rows = fetch_day_rows(session, title_list_map, target_eng_day, prev_data)

    daily_path = f"data/daily/{target_eng_day}.csv"
    save_csv(daily_path, rows)
    print(f"저장 완료: {daily_path} ({len(rows)}행)")


def publish_weekly():
    """data/daily/MONDAY~SUNDAY.csv 7일 치를 병합해 주간 CSV 및 data/index.json을 갱신"""
    missing = [d for d in WEEKDAY_KEYS if not os.path.exists(f"data/daily/{d}.csv")]
    if missing:
        print(f"[건너뜀] 누락된 요일 파일: {', '.join(missing)}")
        return

    merged = []
    for d in WEEKDAY_KEYS:
        with open(f"data/daily/{d}.csv", mode="r", encoding="utf-8-sig") as f:
            merged.extend(csv.DictReader(f))

    today_kst = datetime.now(KST).strftime("%Y-%m-%d")
    out_path = f"data/webtoon_metrics_{today_kst}.csv"
    save_csv(out_path, merged)
    update_index_json()
    print(f"주간 병합 완료: {out_path} ({len(merged)}행)")


def collect_weekly():
    """주 1회 실행용(GitHub Actions 기본값): 월~일 전체 상위 연재작을 수집해 주간 CSV 및 data/index.json 저장"""
    now_kst = datetime.now(KST)
    today_kst = now_kst.strftime("%Y-%m-%d")

    session = requests.Session()
    session.headers.update(HEADERS)
    prev_data = load_previous_week_data()

    res = session.get(
        "https://comic.naver.com/api/webtoon/titlelist/weekday",
        params={"order": ORDER_TYPE},
        timeout=15,
    )
    res.raise_for_status()
    title_list_map = res.json().get("titleListMap", {})

    print(f"[{now_kst.strftime('%Y-%m-%d %H:%M KST')}] 주간 전체 수집 시작 (월~일)")
    all_rows = []
    for eng_day in WEEKDAY_KEYS:
        all_rows.extend(fetch_day_rows(session, title_list_map, eng_day, prev_data))

    out_path = f"data/webtoon_metrics_{today_kst}.csv"
    save_csv(out_path, all_rows)
    update_index_json()
    print(f"주간 수집 완료: {out_path} ({len(all_rows)}행)")


if __name__ == "__main__":
    mode = sys.argv[1].lower() if len(sys.argv) > 1 else "weekly"
    if mode == "daily":
        collect_daily()
    elif mode == "publish":
        publish_weekly()
    else:
        collect_weekly()
