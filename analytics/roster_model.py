"""로스터(개인 기량) 반영 모델 — 배구·농구·하키 공통.

아이디어: 팀 폼을 계산할 때 '오늘 나오는 선수 구성과 비슷했던 경기'에 더 큰 가중치를 준다.
- 각 선수의 비중(weight) = 직전 경기들에서의 기여도 평균
    배구: 득점 점유율 / 농구: 출전 시간 점유율 / 하키(NHL 스케이터): TOI 점유율×(1+포인트 비중)
- 과거 경기 i의 유사도 sim_i = 오늘 라인업 선수들 비중 중 그 경기에 실제 뛴 선수들 비중의 합
  (외국인 교체·주포 장기결장·복귀가 자동으로 반영됨)
- 경기 가중치 = 최근성(최근 10경기 1.0, 그 이전 0.5) × sim_i^2

사용:
  python3 analytics/roster_model.py backtest KOVO       # 기존 방식 vs 로스터 방식 비교
  python3 analytics/roster_model.py predict KBL "홈팀" "원정팀" [--out 홈:선수,선수] [--out 원정:선수]
"""
import glob
import json
import math
import os
import sys
from collections import defaultdict

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
SPORT = {"KOVO": "vb", "WKOVO": "vb", "KBL": "bb", "WKBL": "bb", "BLEAGUE": "bb", "NBA": "bb",
         "NBL": "bb", "CBA": "bb", "NHL": "hk"}
# 백테스트(2026-12-23) 결과로 정한 리그별 로스터 가중 강도. 0 = 로스터 가중 미사용(기존 방식이 더 나았던 리그)
# 2026-12-23 백테스트: 자동 가중(전체 명단·핵심 선수 모두)은 기존 방식 대비 일관된 개선 없음 → 기본 0(미사용).
# 대신 아래 changes() 로 "주전 구성 변화"를 감지해 변화 이후 성적을 따로 보여준다. 데이터가 쌓이면 RM_EXP로 재검증.
EXP = {}
CORE = {"KOVO": 2, "WKOVO": 2, "KBL": 3, "WKBL": 3, "BLEAGUE": 3, "NBA": 3, "NBL": 3, "CBA": 3, "NHL": 4}
SINCE = {"NBA": "2026-10-20", "NHL": "2026-10-07", "BLEAGUE": "2026-09-15", "NBL": "2026-09-01"}


def _min(v):
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v)
    if ":" in s:
        m, sec = s.split(":")[:2]
        return int(m or 0) + int(sec or 0) / 60
    try:
        return float(s)
    except ValueError:
        return 0.0


def load(lg):
    G = {}
    since = SINCE.get(lg, "2026-10-01")
    for f in glob.glob(f"{DATA}/{lg}/daily/*.json") + glob.glob(f"{DATA}/{lg}/historical/*.json"):
        for g in json.load(open(f)).get("games", []):
            t = g.get("start_utc") or g.get("start_kst") or ""
            if t < since:
                continue
            key = g.get("game_id") or (t[:10], g["home_team"])
            if SPORT[lg] == "vb":
                if g.get("home_sets") is None:
                    continue
            elif g.get("home_score") is None:
                continue
            if lg == "NHL" and g.get("game_type") not in (None, "REG"):
                continue
            G[key] = g
    return sorted(G.values(), key=lambda g: g.get("start_utc") or g.get("start_kst"))


def team_key(lg, g, side):
    return g.get(f"{side}_abbrev") if lg in ("NBA", "NHL") else g[f"{side}_team"]


def players(lg, g, side):
    """그 경기에 실제로 뛴 선수 {이름: 기여도 원값}"""
    sp = SPORT[lg]
    out = {}
    if sp == "hk":
        for p in g.get(f"{side}_skaters") or []:
            toi = _min(p.get("toi"))
            if toi > 0:
                out[p["name"]] = toi * (1 + 0.5 * (p.get("pts") or 0))
        return out
    for p in g.get(f"{side}_players") or []:
        if sp == "vb":
            v = float(p.get("pts") or 0) + 0.5 * float(p.get("sets") or 0)  # 세터·리베로도 최소 비중
        else:
            if p.get("dnp"):
                continue
            v = _min(p.get("min", p.get("minutes")))
        if v > 0:
            out[p["name"]] = v
    return out


def result(lg, g, side):
    o = "away" if side == "home" else "home"
    sp = SPORT[lg]
    if sp == "vb":
        return dict(sw=g[f"{side}_sets"], sl=g[f"{o}_sets"])
    if sp == "hk":
        return dict(f=g.get(f"reg_{side}_score", g[f"{side}_score"]), a=g.get(f"reg_{o}_score", g[f"{o}_score"]))
    return dict(f=g[f"{side}_score"], a=g[f"{o}_score"])


class History:
    def __init__(self, lg):
        self.lg = lg
        self.games = load(lg)
        self.rows = defaultdict(list)  # team -> [(idx, home?, result, players)]
        for i, g in enumerate(self.games):
            for s in ("home", "away"):
                self.rows[team_key(lg, g, s)].append((i, s == "home", result(lg, g, s), players(lg, g, s)))

    def prior(self, team, before):
        return [r for r in self.rows[team] if r[0] < before]

    @staticmethod
    def weights_from(rows, n=5):
        """직전 n경기 평균 점유율 → 선수 비중"""
        agg = defaultdict(float)
        for _, _, _, ps in rows[-n:]:
            tot = sum(ps.values()) or 1
            for k, v in ps.items():
                agg[k] += v / tot / min(n, len(rows[-n:]))
        return agg

    def form(self, team, before, lineup=None, out=(), roster=True, home=None):
        """가중 폼. lineup: 오늘 뛸 선수 목록(없으면 직전 경기 구성), out: 결장 선수"""
        rows = self.prior(team, before)
        if not rows:
            return None
        w_player = self.weights_from(rows)
        if lineup is not None:
            today = {k: w_player.get(k, 0.02) for k in lineup}
        else:
            today = {k: v for k, v in w_player.items()}
        for k in out:
            today.pop(k, None)
        # 핵심 선수(비중 상위 CORE명)만 비교 — 전체 명단 유사도는 벤치 변동 노이즈가 커서 불안정
        core_n = int(os.environ.get("RM_CORE", CORE.get(self.lg, 3)))
        today = dict(sorted(today.items(), key=lambda kv: -kv[1])[:core_n])
        tot_today = sum(today.values()) or 1
        acc = defaultdict(float)
        wsum = 0.0
        n = len(rows)
        for j, (_, is_home, res, ps) in enumerate(rows):
            rec = 1.0 if j >= n - 10 else 0.5
            if roster and float(os.environ.get("RM_EXP", EXP.get(self.lg, 0))) > 0:
                sim = sum(v for k, v in today.items() if k in ps) / tot_today
                w = rec * max(sim, 0.05) ** float(os.environ.get("RM_EXP", EXP.get(self.lg, 0)))
            else:
                w = rec
            for k, v in res.items():
                acc[k] += w * v
            wsum += w
        return {k: v / wsum for k, v in acc.items()}

    def predict(self, home, away, before=None, lineups=(None, None), outs=((), ()), roster=True):
        before = len(self.games) if before is None else before
        H = self.form(home, before, lineups[0], outs[0], roster)
        A = self.form(away, before, lineups[1], outs[1], roster)
        if H is None or A is None:
            return None
        sp = SPORT[self.lg]
        if sp == "vb":
            ph = H["sw"] / max(H["sw"] + H["sl"], 1e-9)
            pa = A["sw"] / max(A["sw"] + A["sl"], 1e-9)
            p = ph * (1 - pa) / max(ph * (1 - pa) + pa * (1 - ph), 1e-9)
            q = 1 - p
            win = p ** 3 + 3 * p ** 3 * q + 6 * p ** 3 * q ** 2
            return dict(set_p=p, home_win=win)
        hca = self._hca(before)
        mh = (H["f"] + A["a"]) / 2
        ma = (A["f"] + H["a"]) / 2
        if sp == "hk":
            lh, la = mh * (1 + hca / 2), ma * (1 - hca / 2)
            return dict(lh=lh, la=la, total=lh + la, margin=lh - la, home_win=_pois_win(lh, la))
        return dict(margin=mh - ma + hca, total=mh + ma, home_win=_ncdf((mh - ma + hca) / 12))

    def _hca(self, before):
        gs = self.games[:before][-400:]
        if not gs:
            return 0
        if SPORT[self.lg] == "hk":
            f = sum(result(self.lg, g, "home")["f"] for g in gs)
            a = sum(result(self.lg, g, "home")["a"] for g in gs)
            return (f - a) / max(f + a, 1)
        return sum(result(self.lg, g, "home")["f"] - result(self.lg, g, "home")["a"] for g in gs) / len(gs)


def _ncdf(z):
    return 0.5 * (1 + math.erf(z / 2 ** 0.5))


def _pois_win(lh, la):
    P = lambda l, k: math.exp(-l) * l ** k / math.factorial(k)
    return sum(P(lh, i) * P(la, j) for i in range(12) for j in range(12) if i > j)


def backtest(lg, min_games=6):
    h = History(lg)
    sp = SPORT[lg]
    stats = {m: defaultdict(float) for m in ("base", "roster")}
    n = 0
    for i, g in enumerate(h.games):
        hk, ak = team_key(lg, g, "home"), team_key(lg, g, "away")
        if len(h.prior(hk, i)) < min_games or len(h.prior(ak, i)) < min_games:
            continue
        lu = (list(players(lg, g, "home")), list(players(lg, g, "away")))
        if not lu[0] or not lu[1]:
            continue
        res = result(lg, g, "home")
        n += 1
        for m, roster in (("base", False), ("roster", True)):
            pr = h.predict(hk, ak, before=i, lineups=lu, roster=roster)
            if pr is None:
                continue
            if sp == "vb":
                y = 1 if res["sw"] > res["sl"] else 0
            else:
                y = 1 if res["f"] > res["a"] else 0
                if sp == "hk" and res["f"] == res["a"]:
                    y = None
                else:
                    stats[m]["mae_margin"] += abs(pr["margin"] - (res["f"] - res["a"]))
                    stats[m]["mae_total"] += abs(pr["total"] - (res["f"] + res["a"]))
                    stats[m]["n_mt"] += 1
            if y is None:
                continue
            p = min(max(pr["home_win"], 0.02), 0.98)
            stats[m]["logloss"] += -(y * math.log(p) + (1 - y) * math.log(1 - p))
            stats[m]["acc"] += 1 if (p > 0.5) == (y == 1) else 0
            stats[m]["n"] += 1
            # 확신 구간(모델 70%+) 적중률 — 실제 픽 후보가 되는 구간
            if p >= .7 or p <= .3:
                stats[m]["conf_n"] += 1
                stats[m]["conf_hit"] += 1 if (p > 0.5) == (y == 1) else 0
    out = {}
    for m, s in stats.items():
        k = s["n"] or 1
        out[m] = dict(n=int(s["n"]), acc=round(s["acc"] / k, 3), logloss=round(s["logloss"] / k, 4),
                      conf=f"{int(s['conf_hit'])}/{int(s['conf_n'])}" + (
                          f" ({s['conf_hit'] / s['conf_n']:.0%})" if s["conf_n"] else ""))
        if s.get("n_mt"):
            out[m]["mae_margin"] = round(s["mae_margin"] / s["n_mt"], 2)
            out[m]["mae_total"] = round(s["mae_total"] / s["n_mt"], 2)
    return out


def changes(lg, team, min_share=0.15):
    """주전 구성 변화 감지: 최근 5경기 핵심 선수(비중 min_share 이상) 중
    (a) 시즌 초반엔 없다가 합류한 선수, (b) 최근 경기에 빠진 기존 핵심 선수를 찾고
    변화 시점 전/후 팀 성적을 나눠 보여준다."""
    h = History(lg)
    rows = h.prior(team, len(h.games))
    if len(rows) < 6:
        return None
    recent = History.weights_from(rows, 5)
    season = History.weights_from(rows, len(rows))
    out = []
    for name, w in sorted(recent.items(), key=lambda kv: -kv[1]):
        if w < min_share:
            continue
        played = [j for j, r in enumerate(rows) if name in r[3]]
        first = played[0]
        if first >= 3:  # 시즌 중 합류
            out.append(("합류", name, w, first))
    for name, w in sorted(season.items(), key=lambda kv: -kv[1]):
        if w < min_share or name in rows[-1][3]:
            continue
        missed = 0
        for r in reversed(rows):
            if name in r[3]:
                break
            missed += 1
        out.append(("결장", name, w, len(rows) - missed))
    res = []
    for kind, name, w, j in out:
        def rec(rs):
            if SPORT[lg] == "vb":
                return f"{sum(r[2]['sw'] > r[2]['sl'] for r in rs)}승 {sum(r[2]['sw'] < r[2]['sl'] for r in rs)}패, 세트 {sum(r[2]['sw'] for r in rs)}-{sum(r[2]['sl'] for r in rs)}"
            return (f"{sum(r[2]['f'] > r[2]['a'] for r in rs)}승 {sum(r[2]['f'] < r[2]['a'] for r in rs)}패, "
                    f"득실 {sum(r[2]['f'] - r[2]['a'] for r in rs) / max(len(rs), 1):+.1f}")
        res.append(f"{team} {kind}: {name}(비중 {w:.0%}) — 이전 {len(rows[:j])}경기 {rec(rows[:j])} / 이후 {len(rows[j:])}경기 {rec(rows[j:])}")
    return res


def main():
    cmd, lg = sys.argv[1], sys.argv[2]
    if cmd == "backtest":
        r = backtest(lg)
        for m, v in r.items():
            print(lg, m, v)
    elif cmd == "changes":
        for t in sys.argv[3:]:
            for line in changes(lg, t) or [f"{t}: 변화 없음"]:
                print(line)
    elif cmd == "predict":
        home, away = sys.argv[3], sys.argv[4]
        outs = [[], []]
        for a in sys.argv[5:]:
            if a.startswith("--out"):
                continue
            side, names = a.split(":", 1)
            outs[0 if side == "홈" else 1] = [x.strip() for x in names.split(",") if x.strip()]
        h = History(lg)
        for m, r in (("기존", False), ("로스터", True)):
            print(m, h.predict(home, away, outs=outs, roster=r))


if __name__ == "__main__":
    main()
