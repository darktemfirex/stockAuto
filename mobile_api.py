"""Mobile response fields. Never serialize raw broker responses or account numbers."""


def balance(view):
    result = {"positions": [], "missing": [], "cash": {}}
    if view.get("trend"):
        result["trend"] = view["trend"]
    changes = view.get("changes") or {}
    for market, section, fields in (
        ("kr", "domestic", ("itg_bnc_qty", "eal_amt", "eal_pls_amt", "pft_rt")),
        ("us", "overseas", ("cns_bse_bnc_qty", "krw_eal_amt", "krw_eal_pls_amt", "eal_pft_rt1")),
    ):
        if not view.get(section):
            result["missing"].append(market)
            continue
        summary, rows = view[section]
        for row in rows:
            code = row.get("iem_cd")
            daily = changes.get("rows", {}).get((market, code)) or {}
            result["positions"].append(dict(market=market, code=code, name=row.get("iem_nm"),
                qty=row.get(fields[0]), amount=row.get(fields[1]), pnl=row.get(fields[2]),
                rate=row.get(fields[3]), change=daily.get("amount"), today=daily.get("today")))
        if market == "kr":
            result["cash"].update({k: summary.get(k) for k in
                ("dca", "nxt_dd_dca", "nxt2_dd_dca", "drn_pbl_amt", "nas_amt", "tot_aet_amt")})
        else:
            result["cash"].update({k: summary.get(k) for k in ("krw_dca", "eal_amt_sum")})
            result["cash"]["fx"] = next((r.get("tdt_sby_bse_xcg_rt") for r in rows
                                        if r.get("tdt_sby_bse_xcg_rt")), None)
    if not result["missing"]:
        kr, us = view["domestic"][0], view["overseas"][0]
        def both(a, b):
            return float(kr.get(a) or 0) + float(us.get(b) or 0)
        result.update(total=both("tot_aet_amt", "eal_amt_sum"), pnl=both("tot_eal_pls", "eal_pls_sum_amt"),
                      cost=both("tot_byn_amt", "abk_amt"), daily=changes.get("total"))
    return result
