import sys
import os
from datetime import datetime, timedelta
from collectors.mlb_collector import MLBCollector
from collectors.nhl_collector import NHLCollector
from collectors.nfl_collector import NFLCollector
from collectors.khl_collector import KHLCollector
from collectors.nba_collector import NBACollector
from collectors.kbl_collector import KBLCollector
from collectors.kovo_collector import KOVOCollector
from collectors.flashscore_kbl import FlashscoreKBL
from collectors.flashscore_hockey_collector import FlashscoreHockeyCollector
from collectors.flashscore_soccer import FlashscoreSoccer, SOCCER_LEAGUES
from collectors.abl_statsapi import ABLCollector
from collectors.lmp_statsapi import LMPCollector
from collectors.nbl_collector import NBLCollector
from uploader.github_uploader import GitHubUploader

def get_dates(manual_date: str = None, manual_mlb_date: str = None):
    kst_now = datetime.utcnow() + timedelta(hours=9)

    if manual_date and manual_mlb_date:
        return manual_date, manual_mlb_date

    if manual_date:
        # 수동 날짜 입력 시 MLB는 같은 날짜
        return manual_date, manual_date

    # 자동 실행 시
    # NPB: KST 어제
    npb_date = (kst_now - timedelta(days=1)).strftime("%Y%m%d")
    # MLB: KST 오늘 -1일 (미국 어제 경기)
    mlb_date = (kst_now - timedelta(days=1)).strftime("%Y%m%d")

    return npb_date, mlb_date

def run_daily(date: str = None, mlb_date: str = None):
    npb_date, mlb_date = get_dates(date, mlb_date)

    print(f"===== 수집 시작 =====")
    print(f"NPB/KBO 날짜: {npb_date} (KST 기준)")
    print(f"MLB 날짜: {mlb_date} (미국 현지 기준)")

    uploader = GitHubUploader()

    # COLLECT_SCOPE=eurasia: KST 아침 보조 실행 — 북미 리그는 아직 경기 중이라 건너뛰고
    # KHL·유럽 하키·아시아 리그만 수집 (북미는 저녁 정규 실행에서 수집)
    eurasia_only = os.environ.get("COLLECT_SCOPE", "").lower() == "eurasia"
    if eurasia_only:
        print("  [SCOPE] eurasia — MLB·NHL·AHL·NFL·NBA 건너뜀")
    else:
        # MLB 수집
        try:
            mlb = MLBCollector()
            data = mlb.collect_daily(mlb_date)
            if data["games"]:
                uploader.upload_json(data, "MLB", mlb_date, "daily")
                player_data = extract_player_data(data, "MLB", mlb_date)
                if player_data["players"]:
                    uploader.upload_json(player_data, "MLB", mlb_date, "players")
                print(f"  [MLB] {len(data['games'])}경기 완료")
            else:
                print(f"  [MLB] 경기 없음")
        except Exception as e:
            print(f"  [MLB] 실패: {e}")

        # NHL 수집 (북미 현지 날짜 = MLB와 동일 기준)
        try:
            nhl = NHLCollector()
            nhl_data = nhl.collect_daily(mlb_date)
            if nhl_data["games"]:
                uploader.upload_json(nhl_data, "NHL", mlb_date, "daily")
                print(f"  [NHL] {len(nhl_data['games'])}경기 완료")
            else:
                print(f"  [NHL] 경기 없음")
        except Exception as e:
            print(f"  [NHL] 실패: {e}")

        # AHL 수집 (북미 현지 날짜 = NHL과 동일 기준, Flashscore 피드)
        try:
            ahl_data = FlashscoreHockeyCollector("AHL").collect_daily(mlb_date)
            if ahl_data["games"]:
                uploader.upload_json(ahl_data, "AHL", mlb_date, "daily")
                print(f"  [AHL] {len(ahl_data['games'])}경기 완료")
            else:
                print(f"  [AHL] 경기 없음")
        except Exception as e:
            print(f"  [AHL] 실패: {e}")

        # 멕시코 퍼시픽리그 LMP (멕시코 현지 날짜 = MLB와 같은 기준, MLB StatsAPI leagueId=132)
        try:
            lmp_data = LMPCollector().collect_daily(mlb_date)
            if lmp_data["games"]:
                uploader.upload_json(lmp_data, "LMP", mlb_date, "daily")
                print(f"  [LMP] {len(lmp_data['games'])}경기 완료")
            else:
                print(f"  [LMP] 경기 없음")
        except Exception as e:
            print(f"  [LMP] 실패: {e}")

        # 캐나다 주니어 OHL (북미 현지 날짜, Flashscore 피드)
        try:
            ohl_data = FlashscoreHockeyCollector("OHL").collect_daily(mlb_date)
            if ohl_data["games"]:
                uploader.upload_json(ohl_data, "OHL", mlb_date, "daily")
                print(f"  [OHL] {len(ohl_data['games'])}경기 완료")
            else:
                print(f"  [OHL] 경기 없음")
        except Exception as e:
            print(f"  [OHL] 실패: {e}")

        # 자동 실행일 때만: 최근 며칠 중 파일이 없는 날짜를 재수집 (크론 지연·스킵 대비)
        if not date:
            catch_up(uploader, mlb_date, {"NHL": NHLCollector, "NBA": NBACollector,
                                          "AHL": lambda: FlashscoreHockeyCollector("AHL"),
                                          "OHL": lambda: FlashscoreHockeyCollector("OHL"),
                                          "LMP": LMPCollector,
                                          # NFL: 일요일 경기는 월요일 정규 실행이 KST 자정을 넘기면
                                          # 대상 날짜가 월요일로 밀려 영구 누락됐음 → 누락분 재수집 대상에 포함
                                          "NFL": NFLCollector})

        # NFL 수집 (미국 현지 날짜 = MLB와 동일 기준, 경기 있는 날만 파일 생성)
        try:
            nfl = NFLCollector()
            nfl_data = nfl.collect_daily(mlb_date)
            if nfl_data["games"]:
                uploader.upload_json(nfl_data, "NFL", mlb_date, "daily")
                print(f"  [NFL] {len(nfl_data['games'])}경기 완료")
            else:
                print(f"  [NFL] 경기 없음")
        except Exception as e:
            print(f"  [NFL] 실패: {e}")

        # NBA 수집 (미국 현지 날짜 = MLB와 동일 기준)
        try:
            nba = NBACollector()
            nba_data = nba.collect_daily(mlb_date)
            if nba_data["games"]:
                uploader.upload_json(nba_data, "NBA", mlb_date, "daily")
                print(f"  [NBA] {len(nba_data['games'])}경기 완료")
            else:
                print(f"  [NBA] 경기 없음")
        except Exception as e:
            print(f"  [NBA] 실패: {e}")

    # KHL 수집 (모스크바 날짜 = KST 어제, NPB와 동일 기준)
    try:
        khl = KHLCollector()
        khl_data = khl.collect_daily(npb_date)
        if khl_data["games"]:
            uploader.upload_json(khl_data, "KHL", npb_date, "daily")
            print(f"  [KHL] {len(khl_data['games'])}경기 완료")
        else:
            print(f"  [KHL] 경기 없음")
    except Exception as e:
        print(f"  [KHL] 실패: {e}")

    # KBL 수집 (한국 날짜 = KST 어제, NPB와 동일 기준)
    try:
        kbl = KBLCollector()
        kbl_data = kbl.collect_daily(npb_date)
        if kbl_data["games"]:
            uploader.upload_json(kbl_data, "KBL", npb_date, "daily")
            print(f"  [KBL] {len(kbl_data['games'])}경기 완료")
        else:
            print(f"  [KBL] 경기 없음")
    except Exception as e:
        print(f"  [KBL] 실패: {e}")

    # WKBL 여자프로농구 수집 (한국 날짜 = KST 어제, Flashscore 피드 — 네이버 수집기 없음)
    try:
        wkbl_data = FlashscoreKBL("WKBL").collect_daily(npb_date)
        if wkbl_data["games"]:
            uploader.upload_json(wkbl_data, "WKBL", npb_date, "daily")
            print(f"  [WKBL] {len(wkbl_data['games'])}경기 완료")
        else:
            print(f"  [WKBL] 경기 없음")
    except Exception as e:
        print(f"  [WKBL] 실패: {e}")

    # B리그(일본 B.League Premier) 수집 (JST = KST 같은 날짜 → KST 어제, Flashscore 피드)
    try:
        bl_data = FlashscoreKBL("BLEAGUE").collect_daily(npb_date)
        if bl_data["games"]:
            uploader.upload_json(bl_data, "BLEAGUE", npb_date, "daily")
            print(f"  [BLEAGUE] {len(bl_data['games'])}경기 완료")
        else:
            print(f"  [BLEAGUE] 경기 없음")
    except Exception as e:
        print(f"  [BLEAGUE] 실패: {e}")

    # CBA(중국 남자프로농구) 수집 (KST 날짜 = KST 어제, Flashscore 피드)
    try:
        cba_data = FlashscoreKBL("CBA").collect_daily(npb_date)
        if cba_data["games"]:
            uploader.upload_json(cba_data, "CBA", npb_date, "daily")
            print(f"  [CBA] {len(cba_data['games'])}경기 완료")
        else:
            print(f"  [CBA] 경기 없음")
    except Exception as e:
        print(f"  [CBA] 실패: {e}")

    # 유럽 클럽대항전·SBL·BNXT 농구 수집 (2026-12-15 추가)
    from collectors.flashscore_kbl import EXTRA_BB
    for _lg in EXTRA_BB:
        try:
            _d = FlashscoreKBL(_lg).collect_daily(npb_date)
            if _d["games"]:
                uploader.upload_json(_d, _lg, npb_date, "daily")
                print(f"  [{_lg}] {len(_d['games'])}경기 완료")
            else:
                print(f"  [{_lg}] 경기 없음")
        except Exception as e:
            print(f"  [{_lg}] 실패: {e}")

    # V-리그 남자부(KOVO)·여자부(WKOVO) 수집 (한국 날짜 = KST 어제, 컵대회 포함)
    for league in ("KOVO", "WKOVO"):
        try:
            v_data = KOVOCollector(league).collect_daily(npb_date)
            if v_data["games"]:
                uploader.upload_json(v_data, league, npb_date, "daily")
                print(f"  [{league}] {len(v_data['games'])}경기 완료")
            else:
                print(f"  [{league}] 경기 없음")
        except Exception as e:
            print(f"  [{league}] 실패: {e}")

    # 독일 DEL · 체코 엑스트라리가 · 핀란드 Liiga · 스웨덴 SHL · 아시아리그(ALH) (현지 날짜 = KST 어제, Flashscore 피드)
    for league in ("DEL", "CZE", "LIIGA", "SHL", "ALH"):
        try:
            eu = FlashscoreHockeyCollector(league).collect_daily(npb_date)
            if eu["games"]:
                uploader.upload_json(eu, league, npb_date, "daily")
                print(f"  [{league}] {len(eu['games'])}경기 완료")
            else:
                print(f"  [{league}] 경기 없음")
        except Exception as e:
            print(f"  [{league}] 실패: {e}")

    # DEL 시즌 골리 기록표 (공식 penny-del.org) — 골리별 SV%·GAA
    try:
        from collectors.goalie_sources import del_goalie_table
        gt = del_goalie_table(npb_date)
        if gt["goalies"]:
            uploader.upload_json(gt, "DEL", npb_date, "goalies")
            print(f"  [DEL 골리] {len(gt['goalies'])}명 완료")
            del_fill_game_goalies(uploader, gt, npb_date)
    except Exception as e:
        print(f"  [DEL 골리] 실패: {e}")

    # SHL 시즌 골리 기록표 (공식 stats.swehockey.se) — Flashscore 라인업 피드 중단 대체
    try:
        from collectors.goalie_sources import shl_goalie_table
        gt = shl_goalie_table(npb_date)
        if gt["goalies"]:
            uploader.upload_json(gt, "SHL", npb_date, "goalies")
            print(f"  [SHL 골리] {len(gt['goalies'])}명 완료")
    except Exception as e:
        print(f"  [SHL 골리] 실패: {e}")

    # J리그(J1~J3)·K리그(K1·K2) 축구 (현지 날짜 = KST 어제, Flashscore 피드)
    for league in SOCCER_LEAGUES:
        try:
            fb = FlashscoreSoccer(league).collect_daily(npb_date)
            if fb["games"]:
                uploader.upload_json(fb, league, npb_date, "daily")
                print(f"  [{league}] {len(fb['games'])}경기 완료")
            else:
                print(f"  [{league}] 경기 없음")
        except Exception as e:
            print(f"  [{league}] 실패: {e}")

    # 호주 NBL 농구 (KST 날짜 = KST 어제, ESPN 공개 API)
    try:
        nbl_data = NBLCollector().collect_daily(npb_date)
        if nbl_data["games"]:
            uploader.upload_json(nbl_data, "NBL", npb_date, "daily")
            print(f"  [NBL] {len(nbl_data['games'])}경기 완료")
        else:
            print(f"  [NBL] 경기 없음")
    except Exception as e:
        print(f"  [NBL] 실패: {e}")

    # 호주 프로야구(ABL) (KST 날짜 = KST 어제, MLB StatsAPI sportId=17 leagueId=595)
    try:
        abl_data = ABLCollector().collect_daily(npb_date)
        if abl_data["games"]:
            uploader.upload_json(abl_data, "ABL", npb_date, "daily")
            print(f"  [ABL] {len(abl_data['games'])}경기 완료")
        else:
            print(f"  [ABL] 경기 없음")
    except Exception as e:
        print(f"  [ABL] 실패: {e}")

    if not date:
        catch_up(uploader, npb_date, {"KHL": KHLCollector,
                                      "DEL": lambda: FlashscoreHockeyCollector("DEL"),
                                      "CZE": lambda: FlashscoreHockeyCollector("CZE"),
                                      "LIIGA": lambda: FlashscoreHockeyCollector("LIIGA"),
                                      "SHL": lambda: FlashscoreHockeyCollector("SHL"),
                                      "ALH": lambda: FlashscoreHockeyCollector("ALH"),
                                      "KBL": KBLCollector,
                                      "WKBL": lambda: FlashscoreKBL("WKBL"),
                                      "BLEAGUE": lambda: FlashscoreKBL("BLEAGUE"),
                                      "CBA": lambda: FlashscoreKBL("CBA"),
                                      **{lg: (lambda lg=lg: FlashscoreKBL(lg)) for lg in ("EUROLEAGUE", "EUROCUP", "FIBAEC", "BCL", "SBL", "BNXT")},
                                      "KOVO": lambda: KOVOCollector("KOVO"),
                                      "WKOVO": lambda: KOVOCollector("WKOVO"),
                                      "ABL": ABLCollector,
                                      "NBL": NBLCollector,
                                      **{lg: (lambda lg=lg: FlashscoreSoccer(lg)) for lg in SOCCER_LEAGUES}})

    # NPB/KBO는 별도 스크래퍼 구성 예정
    print(f"  [NPB] 별도 스크래퍼 구성 예정")
    print(f"  [KBO] Playwright 기반 별도 구성 예정")

    print(f"===== 완료 =====")

# 크론이 하루 통째로 스킵되면 3일 창으로는 복구 전에 날짜가 창 밖으로 밀려남 (2026-10-14 KHL 누락 사례)
CATCH_UP_DAYS = 7


def catch_up(uploader, base_date: str, collectors: dict, days: int = CATCH_UP_DAYS):
    """base_date 이전 N일 중 daily 파일이 없는 날짜를 다시 수집.

    GitHub Actions 크론은 수 시간씩 밀리거나 건너뛰는 일이 있고,
    실행이 KST 자정을 넘기면 대상 날짜가 하루 밀려 그 날짜가 영구 누락된다.
    경기 없는 날은 파일이 안 생기므로 매번 API 1회만 조회하고 넘어간다.
    """
    base = datetime.strptime(base_date, "%Y%m%d")
    for league, cls in collectors.items():
        col = None   # 리그당 한 번만 생성 (Flashscore 수집기는 시즌 목록을 인스턴스에 캐시)
        for i in range(1, days + 1):
            d = (base - timedelta(days=i)).strftime("%Y%m%d")
            if uploader.file_exists(league, d, "daily"):
                continue
            try:
                col = col or cls()
                data = col.collect_daily(d)
                if data["games"]:
                    uploader.upload_json(data, league, d, "daily")
                    print(f"  [{league}] 누락분 {d} 재수집 {len(data['games'])}경기")
            except Exception as e:
                print(f"  [{league}] 누락분 {d} 재수집 실패: {e}")


def extract_player_data(data: dict, league: str, date: str) -> dict:
    players = {}

    for game in data["games"]:
        home = game.get("home_team", "")
        away = game.get("away_team", "")

        for side, team in [("home_pitchers", home), ("away_pitchers", away)]:
            for p in game.get(side, []):
                name = p.get("name", "")
                if not name:
                    continue
                key = f"{team}_{name}"
                if key not in players:
                    players[key] = {
                        "name": name,
                        "team": team,
                        "type": "pitcher",
                        "games": []
                    }
                players[key]["games"].append({
                    "date": date,
                    "opponent": away if side == "home_pitchers" else home,
                    "is_starter": p.get("is_starter", False),
                    "result": p.get("result", ""),
                    "ip": p.get("ip", "0"),
                    "h": p.get("h", 0),
                    "bb": p.get("bb", 0),
                    "k": p.get("k", 0),
                    "er": p.get("er", 0),
                    "era": p.get("era", "0.00"),
                    "pitches": p.get("pitches", 0)
                })

        for side, team in [("home_batters", home), ("away_batters", away)]:
            for b in game.get(side, []):
                name = b.get("name", "")
                if not name:
                    continue
                key = f"{team}_{name}"
                if key not in players:
                    players[key] = {
                        "name": name,
                        "team": team,
                        "type": "batter",
                        "games": []
                    }
                players[key]["games"].append({
                    "date": date,
                    "opponent": away if side == "home_batters" else home,
                    "order": b.get("order", 0),
                    "position": b.get("position", ""),
                    "ab": b.get("ab", 0),
                    "h": b.get("h", 0),
                    "hr": b.get("hr", 0),
                    "rbi": b.get("rbi", 0),
                    "bb": b.get("bb", 0),
                    "k": b.get("k", 0),
                    "avg": b.get("avg", ".000")
                })

    return {
        "date": date,
        "league": league,
        "players": list(players.values())
    }


def del_fill_game_goalies(uploader, cur_tbl: dict, date: str):
    """DEL 경기별 골리 역산: 직전 골리표(저장소 체크아웃본)와 오늘 표 비교 → 그 사이 경기 파일에 골리 채워 재업로드.
    Flashscore 라인업 피드 공백(2026-11-12~) 대체."""
    import glob, json, os
    from collectors.goalie_sources import del_assign_goalies
    tbls = sorted(f for f in glob.glob("data/DEL/goalies/*.json") if os.path.basename(f)[:8] < date)
    if not tbls:
        print("  [DEL 경기 골리] 직전 골리표 없음 → 건너뜀")
        return
    prev_date = os.path.basename(tbls[-1])[:8]
    prev_tbl = json.load(open(tbls[-1], encoding="utf-8"))
    files = {}
    for f in glob.glob("data/DEL/daily/*.json"):
        d = os.path.basename(f)[:8]
        if prev_date < d <= date:
            files[d] = json.load(open(f, encoding="utf-8"))
    if date not in files:                                   # 오늘 수집분은 API로만 올라가 로컬에 없음
        try:
            files[date] = FlashscoreHockeyCollector("DEL").collect_daily(date)
        except Exception as e:
            print(f"  [DEL 경기 골리] 오늘 경기 재수집 실패: {e}")
    games = [g for d in files.values() for g in d.get("games", [])]
    got = del_assign_goalies(prev_tbl, cur_tbl, games)
    n = 0
    for d, data in files.items():
        changed = False
        for g in data.get("games", []):
            for side, line in got.get(g["game_id"], {}).items():
                if not g.get(f"{side}_goalies"):
                    g[f"{side}_goalies"] = line
                    g["goalie_source"] = "penny-del-table-diff"
                    changed = True
                    n += 1
        if changed:
            uploader.upload_json(data, "DEL", d, "daily")
    print(f"  [DEL 경기 골리] 표 {prev_date}→{date} 비교, {n}팀-경기 채움")

if __name__ == "__main__":
    if len(sys.argv) == 3:
        run_daily(sys.argv[1], sys.argv[2])
    elif len(sys.argv) == 2:
        run_daily(sys.argv[1])
    else:
        run_daily()
