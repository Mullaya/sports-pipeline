"""픽 로그 자동 채점.

사용: python analytics/grade_picks.py [data/picks/picks_log.json] [data 경로]

- result가 비어 있는 픽만 일별 결과 파일로 채점하고, 채점 결과를 로그에 다시 기록한다.
- 자동 채점 리그: MLB·NBA·NHL·KBL·KHL·DEL·CZE·LIIGA·SHL·BLG(B리그, data/BLEAGUE/historical). 그 외(NPB·KBO 등)는 "수동 채점 필요"로 목록만 출력 —
  result/actual을 직접 채워 넣으면 요약에 포함된다.
- 팀 식별자: MLB는 풀네임(예: "Milwaukee Brewers"), NBA·NHL은 파이프라인 약어(예: "UTAH", "EDM"),
  KBL은 영문(예: "Seoul SK")·한글 풀네임("서울 SK")·약칭("SK") 모두 허용(공백 무시).
  BLG는 파이프라인 한글명 기준 공백 무시 비교 + BLG_ALIAS(예: "치바제츠"→"지바 제츠").
- HDP의 line은 side 팀 기준 핸디캡(+1.5, -4.5 등).
- 유럽 하키(KHL·DEL·CZE·LIIGA·SHL)는 파이프라인 팀명 기준, 악센트·대소문자 무시 + 부분 일치 허용.
- 정산 기준: NHL·유럽 하키는 정규시간(ML3W·TOTAL·HDP 모두), MLB·NBA·KBL·BLG는 연장 포함.
- ML3W(하키 3way 승): 정규시간 무승부면 LOSS.
- F5_TOTAL: MLB 1~5회 합계(inning_scores). line이 없으면 채점하지 않는다.
- AH는 HDP, OU는 TOTAL과 같은 방식으로 채점. side는 팀명 또는 "home"/"away"(ML·HDP), "OVER"/"UNDER"(대소문자 무시).
- date는 현지(US) 경기일(YYYYMMDD)이 원칙. "2026-12-01" 형식도 허용하고, 그 날짜 파일에서 경기를 못 찾으면
  하루 전 파일(KST로 기록된 북미 경기)에서 다시 찾은 뒤 [경고 날짜]를 출력한다.
- NBA는 파이프라인 마감 라인(closing_line)으로 close_line·clv를 채운다(clv > 0 = 마감보다 유리한 숫자).
"""
import json
import os
import sys
import unicodedata
from datetime import datetime, timedelta
from collections import defaultdict

LOG = sys.argv[1] if len(sys.argv) > 1 else "data/picks/picks_log.json"
DATA = sys.argv[2] if len(sys.argv) > 2 else "data"

DAILY = {
    "MLB": "MLB/daily/{d}.json",
    "NBA": "NBA/daily/{d} nba.json",
    "NHL": "NHL/daily/{d} nhl.json",
    "KBL": "KBL/daily/{d} kbl.json",
    "KHL": "KHL/daily/{d} khl.json",
    "DEL": "DEL/daily/{d} del.json",
    "CZE": "CZE/daily/{d} cze.json",
    "LIIGA": "LIIGA/daily/{d} liiga.json",
    "SHL": "SHL/daily/{d} shl.json",
    "BLG": "BLEAGUE/historical/{d}.json",  # 픽 로그 리그명 BLG = 파이프라인 BLEAGUE
}
EU_HOCKEY = ("KHL", "DEL", "CZE", "LIIGA", "SHL")
REG_TIME = ("NHL",) + EU_HOCKEY

# KBL: 영문·한글 풀네임 → 파이프라인 약칭(home_short/away_short)
KBL_ALIAS = {
    "seoul sk": "SK", "서울 sk": "SK",
    "seoul samsung": "삼성", "서울 삼성": "삼성",
    "busan kcc": "KCC", "부산 kcc": "KCC",
    "suwon kt": "KT", "수원 kt": "KT",
    "anyang jung kwan jang": "정관장", "anyang jungkwanjang": "정관장", "anyang kgc": "정관장", "kgc": "정관장", "안양 정관장": "정관장",
    "ulsan hyundai mobis": "현대모비스", "울산 현대모비스": "현대모비스",
    "wonju db": "DB", "원주 db": "DB",
    "goyang sono": "고양소노", "고양 소노": "고양소노",
    "daegu kogas": "한국가스공사", "daegu korea gas corporation": "한국가스공사", "대구 한국가스공사": "한국가스공사",
    "changwon lg": "LG", "창원 lg": "LG",
}
KBL_ALIAS = {k.replace(" ", ""): v for k, v in KBL_ALIAS.items()}  # "울산현대모비스"·"울산 현대모비스" 모두 허용

# B리그: 픽 로그 표기 → 파이프라인 home_team 표기(공백 무시 비교). 파이프라인 한글명·일본어 약칭·코드도 그대로 허용
BLG_ALIAS = {
    "치바제츠": "지바제츠", "치바": "지바제츠", "chiba_j": "지바제츠",
    "알바크도쿄": "알바르크도쿄", "a도쿄": "알바르크도쿄",
    "시부야": "선로커즈도쿄", "선로커즈시부야": "선로커즈도쿄",
    "알티리치바": "알티리지바",
    "나고야": "나고야d",
    "요코하마": "요코하마bc",
}


def _norm(name):
    n = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return " ".join(n.replace(".", " ").split())


def _blg_key(name):
    k = (name or "").replace(" ", "").lower()
    return BLG_ALIAS.get(k, k)


def same_team(league, a, b):
    if league == "KBL":
        return (a or "").replace(" ", "") == (b or "").replace(" ", "")
    if league == "BLG":
        return bool(a and b) and _blg_key(a) == _blg_key(b)
    if league not in EU_HOCKEY:
        return a == b
    a, b = _norm(a or ""), _norm(b or "")
    if not (a and b):
        return False
    a2, b2 = a.replace(" ", ""), b.replace(" ", "")  # "HV 71" vs "HV71"
    return a == b or a in b or b in a or a2 == b2 or a2 in b2 or b2 in a2


def canon(league, name):
    if name is None:
        return None
    if league == "KBL":
        return KBL_ALIAS.get(name.replace(" ", "").lower(), name.strip())
    return name


def load_games(league, date):
    path = os.path.join(DATA, DAILY[league].format(d=date))
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f).get("games", [])


def scores(league, g):
    """(away, home, away_score, home_score) — NHL은 정규시간 스코어."""
    if league == "MLB":
        return g["away_team"], g["home_team"], g["away_score"], g["home_score"]
    if league == "NHL":
        return g["away_abbrev"], g["home_abbrev"], g["reg_away_score"], g["reg_home_score"]
    if league == "KBL":
        return g["away_short"], g["home_short"], g["away_score"], g["home_score"]
    if league == "BLG":
        return g["away_team"], g["home_team"], g["away_score"], g["home_score"]
    if league in EU_HOCKEY:
        return g["away_team"], g["home_team"], g["reg_away_score"], g["reg_home_score"]
    return g["away_abbrev"], g["home_abbrev"], g["away_score"], g["home_score"]


def _match(league, g, which, name):
    """파이프라인 약어 외에 풀네임(home_team, 예: "Cleveland Cavaliers")도 허용 — NBA 픽은 풀네임으로 기록됨."""
    a, h, _, _ = scores(league, g)
    if same_team(league, a if which == "away" else h, name):
        return True
    if league in ("NBA", "NHL"):
        full = g.get(f"{which}_team") or ""
        return bool(name) and (full == name or (len(full) > 3 and full in name))
    return False


def find_game(league, games, away, home):
    away, home = canon(league, away), canon(league, home)
    for g in games:
        if g.get("home_score") is None:
            continue
        if _match(league, g, "away", away) and _match(league, g, "home", home):
            return g, False
        if _match(league, g, "away", home) and _match(league, g, "home", away):
            return g, True
    return None, False


def norm_date(d):
    return str(d).replace("-", "")


def prev_date(d):
    return (datetime.strptime(d, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")


def kst_date_ok(g, d):
    """하루 전 파일에서 찾은 경기가 정말 KST로 d일에 열린 경기인지(start_utc 있을 때만 검사)."""
    st = g.get("start_utc")
    if not st:
        return True
    try:
        t = datetime.strptime(st[:16], "%Y-%m-%dT%H:%M") + timedelta(hours=9)
    except ValueError:
        return True
    return t.strftime("%Y%m%d") == d


def is_home_side(league, side, g):
    """side가 "home"/"away"면 그대로, 팀명(약어·풀네임)이면 원정팀과 같은지로 판정."""
    s = str(side).lower()
    if s in ("home", "away"):
        return s == "home"
    return not _match(league, g, "away", side)


def clv_info(p, g):
    """NBA 마감 라인 대비 CLV. HDP/AH: 받은 점수 - 마감 점수, TOTAL/OU: 오버면 마감-픽, 언더면 픽-마감."""
    cl = g.get("closing_line") or {}
    line = p.get("line")
    if line is None:
        return None, None
    m = p["market"]
    if m in ("HDP", "AH") and cl.get("home_spread") is not None:
        close = cl["home_spread"] if is_home_side(p["league"], p["side"], g) else -cl["home_spread"]
        return close, round(line - close, 2)
    if m in ("TOTAL", "OU") and cl.get("total") is not None:
        close = cl["total"]
        return close, round((close - line) if str(p["side"]).upper() == "OVER" else (line - close), 2)
    return None, None


def total_result(tot, line, side):
    if tot == line:
        return "PUSH"
    over = tot > line
    return "WIN" if (over if side == "OVER" else not over) else "LOSS"


def grade(p, g):
    league = p["league"]
    a, h, sa, sh = scores(league, g)
    actual = f"{a} {sa} @ {h} {sh}" + (" (reg)" if league in REG_TIME else "")
    m, line = p["market"], p.get("line")
    side = canon(league, p["side"])
    home = is_home_side(league, side, g)
    if m in ("ML", "ML3W"):
        if sa == sh:
            return "LOSS", actual  # NHL 정규시간 무승부
        return ("WIN" if (sh > sa) == home else "LOSS"), actual
    if m in ("HDP", "AH"):
        mine, opp = (sh, sa) if home else (sa, sh)
        diff = mine + line - opp
        return ("WIN" if diff > 0 else "PUSH" if diff == 0 else "LOSS"), actual
    if m in ("TOTAL", "OU"):
        tot = sa + sh
        return total_result(tot, line, str(side).upper()), f"{actual} 합계 {tot}"
    if m == "F5_TOTAL" and league == "MLB":
        inn = [i for i in g.get("inning_scores", []) if i["inning"] <= 5]
        if len(inn) < 5:
            return None, actual
        tot = sum(i["home"] + i["away"] for i in inn)
        return total_result(tot, line, side), f"{actual} 5회 합계 {tot}"
    return None, actual


def main():
    with open(LOG, encoding="utf-8") as f:
        log = json.load(f)
    picks = log["picks"]
    by_id = {p["id"]: p for p in picks}
    newly, manual = 0, []
    for p in picks:
        if p.get("result"):
            continue
        if p["league"] not in DAILY or (p["market"] == "F5_TOTAL" and p["league"] != "MLB"):
            manual.append(p)
            continue
        if p["market"] in ("TOTAL", "F5_TOTAL", "HDP", "AH", "OU") and p.get("line") is None:
            print(f"[경고] line 없음 — 채점 불가: {p['id']}")
            continue
        d = norm_date(p["date"])
        games = load_games(p["league"], d)
        g, swapped = find_game(p["league"], games, p["away"], p["home"]) if games else (None, False)
        if g is None:
            # KST로 기록된 북미 경기 → 하루 전 현지 경기일 파일에서 재시도
            games2 = load_games(p["league"], prev_date(d))
            if games2:
                g, swapped = find_game(p["league"], games2, p["away"], p["home"])
                if g is not None and not kst_date_ok(g, d):
                    g = None  # 전날 같은 대진(시리즈 연전)일 수 있음 — KST 날짜가 안 맞으면 채택 안 함
                if g is not None:
                    print(f"[경고 날짜] {p['id']} date {p['date']} → {prev_date(d)} 파일에서 찾음 (date는 현지 경기일로 기록)")
        if g is None:
            if games is not None:
                print(f"[경고] 경기 없음: {p['id']} {p['away']} @ {p['home']}")
            continue
        if swapped:
            print(f"[경고] 홈/원정 뒤바뀜: {p['id']} — 기록 기준으로 채점")
        res, actual = grade(p, g)
        if res:
            p["result"], p["actual"] = res, actual
            if p["league"] == "NBA":
                close, clv = clv_info(p, g)
                if close is not None:
                    p["close_line"], p["clv"] = close, clv
            newly += 1
            print(f"채점 {p['id']} {p['market']} {p['side']} {p.get('line')} → {res} ({actual})")

    # NBA 이미 채점된 픽도 마감 라인이 비어 있으면 채움(CLV 추적)
    for p in picks:
        if p["league"] != "NBA" or "close_line" in p or p.get("line") is None \
                or p.get("result") not in ("WIN", "LOSS", "PUSH") or p["market"] not in ("HDP", "AH", "TOTAL", "OU"):
            continue
        d = norm_date(p["date"])
        for dd in (d, prev_date(d)):
            games = load_games("NBA", dd)
            g = find_game("NBA", games, p["away"], p["home"])[0] if games else None
            if g is not None:
                close, clv = clv_info(p, g)
                if close is not None:
                    p["close_line"], p["clv"] = close, clv
                break

    for par in log.get("parlays", []):
        if par.get("result"):
            continue
        rs = [by_id[i].get("result") for i in par["legs"] if i in by_id]
        if "LOSS" in rs:
            par["result"] = "LOSS"
        elif rs and all(r in ("WIN", "PUSH") for r in rs):
            par["result"] = "WIN"

    with open(LOG, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=1)
    print(f"\n신규 채점 {newly}건")

    # 요약 (철회·미채점·PUSH 제외)
    def summarize(key):
        agg = defaultdict(lambda: [0, 0])
        for p in picks:
            if p.get("result") in ("WIN", "LOSS") and key(p) is not None:
                agg[key(p)][0 if p["result"] == "WIN" else 1] += 1
        for k in sorted(agg, key=str):
            w, l = agg[k]
            print(f"  {k}: {w}승 {l}패 ({w / (w + l) * 100:.0f}%)")

    for title, key in [("별점별", lambda p: f"★{p['stars']}"), ("리그별", lambda p: p["league"]),
                       ("마켓별", lambda p: p["market"]), ("날짜별", lambda p: p["date"]),
                       # 픽 순위(같은 날 묶음 안에서 매긴 확신 순서) 복기 — 상위권이 실제로 더 맞는지
                       ("순위대별", lambda p: None if not p.get("rank") else
                        ("1~3위" if p["rank"] <= 3 else "4~6위" if p["rank"] <= 6 else "7위~")),
                       # 마감 라인 대비 CLV(NBA) — 마감보다 나쁜 숫자로 잡은 픽이 실제로 더 새는지
                       ("CLV별(NBA)", lambda p: None if p.get("clv") is None else
                        ("CLV+" if p["clv"] > 0 else "CLV0" if p["clv"] == 0 else "CLV-"))]:
        print(f"[{title}]")
        summarize(key)
    # 같은 경기 복수 픽(결과 연동) 경고 — 미채점 픽 기준
    games_open = defaultdict(list)
    for p in picks:
        if not p.get("result"):
            games_open[(norm_date(p["date"]), p["league"], p["home"], p["away"])].append(p)
    dup = {k: v for k, v in games_open.items() if len(v) > 1}
    if dup:
        print(f"[경고 같은 경기 복수 픽 {len(dup)}경기] 결과가 연동되면 1개만 남길 것")
        for (d, lg, h, a), ps in dup.items():
            print(f"  {d} {lg} {a} @ {h}: " + ", ".join(f"{q['id']} {q['market']} {q['side']} {q.get('line')}" for q in ps))
    # 파리레이 복기 — 조합 적중률과 실패 원인(어떤 다리가 깨졌는지)
    pars = [q for q in log.get("parlays", []) if q.get("result") in ("WIN", "LOSS")]
    if pars:
        print("[파리레이 복기]")
        agg = defaultdict(lambda: [0, 0])
        for q in pars:
            k = 0 if q["result"] == "WIN" else 1
            agg["전체"][k] += 1
            agg[f"{len(q['legs'])}폴더"][k] += 1
            ps = [by_id[i] for i in q["legs"] if i in by_id]
            # 다리 구성(마켓 조합) — 예: ML+TOTAL
            agg["구성:" + "+".join(sorted({"ML" if p["market"] in ("ML","ML3W","ML_REG") else "HDP" if p["market"] in ("HDP","AH") else "OU" if p["market"] in ("TOTAL","OU","F5_TOTAL") else "기타" for p in ps}))][k] += 1
            # 추정 동시 적중률 대비 실제 (est_prob 있으면)
            if q.get("est_prob") is not None:
                band = "추정60%+" if q["est_prob"] >= .6 else "추정45~60%" if q["est_prob"] >= .45 else "추정45%미만"
                agg[band][k] += 1
        for key in sorted(agg, key=str):
            w, l = agg[key]
            print(f"  {key}: {w}승 {l}패 ({w / (w + l) * 100:.0f}%)")
        # 실패 조합에서 깨진 다리의 마켓·리그·별점 분포 → 어떤 다리를 빼야 적중률이 오르는지
        bust = defaultdict(int)
        legs_total = defaultdict(int)
        for q in pars:
            for i in q["legs"]:
                p = by_id.get(i)
                if not p or p.get("result") not in ("WIN", "LOSS"):
                    continue
                for tag in (f"마켓:{p['market']}", f"리그:{p['league']}", f"★{p.get('stars')}",
                            f"방향:{str(p.get('side')).upper()}" if p["market"] in ("TOTAL", "OU") else None):
                    if tag:
                        legs_total[tag] += 1
                        if p["result"] == "LOSS":
                            bust[tag] += 1
        print("  [조합 다리 실패율] (높을수록 조합에서 빼야 할 유형)")
        for tag in sorted(legs_total, key=lambda t: -bust[t] / legs_total[t]):
            if legs_total[tag] >= 2:
                print(f"    {tag}: {bust[tag]}/{legs_total[tag]} 실패 ({bust[tag] / legs_total[tag] * 100:.0f}%)")
    if manual:
        print(f"[수동 채점 필요 {len(manual)}건] result/actual 직접 입력")
        for p in manual:
            print(f"  {p['id']} {p['league']} {p['away']} @ {p['home']} {p['market']} {p['side']} {p.get('line')}")
    pend = [p["id"] for p in picks if not p.get("result") and p not in manual
            and not (p["market"] in ("TOTAL", "F5_TOTAL", "HDP") and p.get("line") is None)]
    if pend:
        print(f"[미채점 {len(pend)}건] 결과 파일 대기: {', '.join(pend)}")


if __name__ == "__main__":
    main()
