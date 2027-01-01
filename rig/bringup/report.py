"""report.py: the bring-up's outputs.

  build_html()      the report: summary tiles and the pass/fail checklist first, then what was
                    read (controller and power, the panels as a grid), then every check
  hardware_yaml()   the rig's hardware record (plan section 5)
  check_table_md()  the catalog as one Markdown table, for review

The page follows the bring-up report of the first prototype (firmware repo, branch
claude/adoring-haslett-7743dc, bench-10-10-v2/bringup_report.py, 2026-12-16): tiles, cards, the
arena as a grid of panel slots, "Not covered by this report" at the end.

Standard library only. The HTML is one file with no links to other files and no script.
"""

from __future__ import annotations

import html
import json
import re

import records
from checks import CHECK, FAIL, NOT_RUN, PASS, STATUS_WORD, run_seconds, run_text

# Colors, cards, tiles and the panel grid are the prototype's.
CSS = """
:root{--page:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;--good:#0aac23;--warn:#fbb315;
--crit:#dc3c3d;--goodtext:#006c10}
@media (prefers-color-scheme:dark){:root{--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;--grid:#303030;--axis:#474747;
--goodtext:#53c556}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:24px 20px 60px}h1{font-size:22px;margin:0 0 2px}h2{font-size:16px;margin:30px 0 10px}
h3{font-size:14px;margin:0 0 2px}h4{font-size:12px;margin:10px 0 0;color:var(--ink2);font-weight:600}
p{margin:2px 0 6px}.sub{color:var(--ink2);margin:0 0 18px}
.card{background:var(--surface);border:1px solid var(--grid);border-radius:8px;padding:14px 16px;margin:0 0 12px}
.card.sim{border-color:var(--warn)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}.tile{background:var(--surface);border:1px solid var(--grid);border-radius:8px;padding:12px 14px}
.tile .k{color:var(--ink2);font-size:12px}.tile .v{font-size:22px;font-weight:600;margin:2px 0}.tile .s{font-size:12px;color:var(--ink2)}
.st{display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:600;white-space:nowrap}
.st i{width:16px;height:16px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;color:#fff;font-style:normal;font-size:11px}
.st.good i{background:var(--good)}.st.warn i{background:var(--warn);color:#0b0b0b}.st.crit i{background:var(--crit)}.st.na i{background:var(--axis)}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:5px 10px 5px 0;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--ink2);font-weight:500;font-size:12px}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
tr.grp td{font-weight:600;padding-top:12px}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:3px 16px;margin:0}.kv dt{color:var(--ink2)}.kv dd{margin:0}
.arena{display:grid;gap:4px}.slot{border:1px solid var(--grid);border-radius:6px;padding:5px 6px;font-size:11px;min-height:54px;background:var(--surface)}
.slot.absent{border-style:dashed;color:var(--ink2);background:transparent}.slot b{font-size:13px}
.note{color:var(--ink2);font-size:12px}ul{margin:6px 0;padding-left:20px}
.small td,.small th{font-size:12px;padding:3px 8px 3px 0}
code{font:12px ui-monospace,Menlo,Consolas,monospace;background:var(--page);padding:1px 4px;border-radius:3px}
details{margin:6px 0 0}summary{cursor:pointer;color:var(--ink2);font-size:12px}
pre{background:var(--page);padding:8px;overflow-x:auto;font-size:12px;margin:6px 0 0}
a{color:inherit}
@media print{body{background:#fff}details{display:none}}
"""

# result status -> the prototype's status mark
ST_KIND = {PASS: "good", CHECK: "warn", FAIL: "crit", NOT_RUN: "na"}
ST_ICON = {"good": "✓", "warn": "!", "crit": "✕", "na": "–"}
WORST = [FAIL, CHECK, NOT_RUN, PASS]  # for a tile that stands for more than one check


def esc(text) -> str:
    return html.escape(str(text), quote=True)


def rich(text: str) -> str:
    """Escape, and show `backticked` words as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(text))


def st(kind: str, text: str) -> str:
    return f'<span class="st {kind}"><i>{ST_ICON[kind]}</i>{esc(text)}</span>'


def badge(status: str) -> str:
    """The mark of one result: PASS, FAIL, CHECK or NOT RUN."""
    return st(ST_KIND[status], STATUS_WORD[status])


def _kv(pairs) -> str:
    if not pairs:
        return ""
    return '<dl class="kv">' + "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in pairs) + "</dl>"


def _data_table(table: dict | None) -> str:
    if not table or not table.get("rows"):
        return ""
    head = "".join(f"<th>{esc(h)}</th>" for h in table["head"])
    body = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in table["rows"])
    return f'<table class="small"><tr>{head}</tr>{body}</table>'


def counts(results: dict) -> dict:
    out = {PASS: 0, FAIL: 0, CHECK: 0, NOT_RUN: 0}
    for r in results.values():
        out[r.status] += 1
    return out


def _worst(results: dict, ids) -> str | None:
    have = [results[i].status for i in ids if i in results]
    return next((s for s in WORST if s in have), None)


def _tile(key: str, value: str, sub: str, results: dict, ids, good: str) -> str:
    """One summary tile. Its mark is the worst result of the checks it stands for."""
    status = _worst(results, ids)
    if status is None:
        mark = st("na", "not run")
    else:
        word = {PASS: good, CHECK: "check", FAIL: "failed", NOT_RUN: "not run"}[status]
        mark = st(ST_KIND[status], word)
    return f'<div class="tile"><div class="k">{esc(key)}</div><div class="v">{esc(value)}</div><div class="s">{esc(sub)}</div><div>{mark}</div></div>'


def _offer_text(pdo: int) -> str:
    """One offer of a USB-C supply. Fixed offers are spelled out; others are shown raw."""
    if pdo >> 30 == 0:
        return f"{((pdo >> 10) & 0x3FF) * 50 / 1000:g} V at {(pdo & 0x3FF) * 10 / 1000:g} A"
    return f"other offer (0x{pdo:08X})"


def _tiles(meta: dict, cat: dict, results: dict, state: dict) -> list[str]:
    fw, mode, inv = state.get("fw"), state.get("mode"), state.get("inventory")
    power, health, met, tail = state.get("power"), state.get("health"), state.get("metronome"), state.get("tail")
    identity = state.get("identity") or {}
    tiles = []
    up = f", up {health['uptime_ms'] // 60000} min" if health else ""
    tiles.append(_tile("Controller", (fw or {}).get("sha") or "no build read", ((fw or {}).get("date") or "") + up, results, ("connect", "firmware"), "answers"))
    if mode:
        tiles.append(
            _tile("Operating mode", mode["label"], f"{mode['panel_display_name']}, {mode['refresh_hz']} frames/s", results, ("board", "mode-after-boot"), "as the mode table")
        )
    if power:
        value = f"{power['contract_mv'] / 1000:g} V / {power['contract_ma'] / 1000:g} A" if power["contract"] else power["pd_state_name"]
        sub = f"power-good {'high' if power['power_good'] else 'LOW'}" + (f", draws {power['supply_ma']} mA now" if power["current_fresh"] else "")
        tiles.append(_tile("Power input", value, sub, results, ("power-input",), "contract held"))
    if inv:
        present = [e for e in inv["entries"] if e["status"] in records.PANEL_PRESENT]
        images = len(set(records.panel_fingerprints(inv).values()))
        if state.get("inventory_changed"):
            # The count is of the last scan; the Panels present result is of the first one.
            tiles.append(
                f'<div class="tile"><div class="k">Panels found</div><div class="v">{len(present)} of {inv["panel_count"]}</div>'
                f'<div class="s">in the last scan</div><div>{st("crit", "changed during the run")}</div></div>'
            )
        else:
            # Counted against the rows the run judged against (see "Arena shape"), as the
            # Panels present check does. The positions the controller drives are said too.
            fit = fitted_positions(state, inv)
            of = fit if fit else inv["panel_count"]  # not known: against every position the controller drives
            in_rows = [e for e in present if e["panel"] <= of]
            sub = f"{images} firmware image{'' if images == 1 else 's'}" + (f"; the controller drives {inv['panel_count']} positions" if of != inv["panel_count"] else "")
            tiles.append(_tile("Panels found", f"{len(in_rows)} of {of}", sub, results, ("panels-present",), "all answer"))
    if "panel-identity" in results:
        tiles.append(
            _tile("Panel identity", f"{len(identity)} read" if identity else "not read", "chip id, label, settings", results, ("panel-identity", "panels-same"), "all the same")
        )
    if tail:
        temps = [r["temp_c"] for r in tail["rows"] if r["temp_c"] is not None]
        if temps:
            tiles.append(_tile("Panel temperature", f"{min(temps):.0f} to {max(temps):.0f} °C", "as the panels last reported", results, ("panel-temperature",), "normal"))
    if met:
        tiles.append(_tile("Metronome", f"{met['metronome_hz']} ticks/s", "display stopped", results, ("metronome-rest",), "on schedule"))
    if health and "load" in health:
        tiles.append(_tile("Controller load", f"{health['load']['busy_permille'] / 10:.0f} %", "share of time busy", results, ("controller-load",), "room to spare"))
    n_all = len(cat["checks"])
    tiles.append(
        f'<div class="tile"><div class="k">Checks in this version</div><div class="v">{len(results)} of {n_all}</div>'
        f'<div class="s">{n_all - len(results)} planned</div><div>{st("na", "third version")}</div></div>'
    )
    return tiles


def _controller_card(meta: dict, state: dict) -> str:
    fw, info, mode, inv = state.get("fw"), state.get("info") or {}, state.get("mode"), state.get("inventory")
    power, health = state.get("power"), state.get("health")
    kv = []
    if fw:
        kv.append(("Firmware", f"{fw['sha'] or 'no commit named'} of {fw['date'] or 'unknown date'}, branch {fw['branch'] or 'unknown'}" + (" (built from changed code)" if fw["dirty"] else "")))
        positions = f", {inv['panel_count']} positions" if inv else ""
        kv.append(("Rows in use" if fw["rows_setting"] else "Build geometry", f"{fw['rows']} rows x {fw['cols']} columns{positions}"))
    if mode:
        kv.append(("Board", f"{mode['board_name'] or 'not reported'} (you named: {meta.get('board') or 'none'})"))
        kv.append(("Operating mode", f"{mode['label']}: {mode['panel_display_name']}, {mode['refresh_hz']} frames/s, display {'running' if mode['running'] else 'stopped'}"))
        kv.append(("Metronome", f"{mode['metronome_hz']} ticks/s, {mode['ticks_per_frame']} ticks per frame, {mode['pairs_per_frame']} panel pairs per frame"))
        kv.append(("Brightness range", f"all-on at range {mode['all_on_range']}, largest range {mode['range_max']}"))
    if health:
        kv.append(("Uptime", f"{health['uptime_ms'] // 1000} s"))
        if "load" in health:
            kv.append(("Controller load", f"busy {health['load']['busy_permille'] / 10:.1f} % now, {health['load']['busy_permille_max'] / 10:.1f} % in the busiest second"))
    if info.get("mac"):
        kv.append(("Network address (MAC)", info["mac"]))
    if info.get("feature_bits") is not None:
        have = [name for name, bit in records.FEATURE.items() if records.has_feature(info, bit)]
        kv.append(("Features", f"{len(have)} of {len(records.FEATURE)} known: " + ", ".join(n.replace("_", " ") for n in have)))
    if power:
        kv.append(("USB-C controller", ("present" if power["chip"] else "ABSENT") + f", state: {power['pd_state_name']}"))
        kv.append(("PD contract", f"{power['contract_mv']} mV / {power['contract_ma']} mA" if power["contract"] else "none"))
        kv.append(("Source offers", "; ".join(_offer_text(p) for p in power["sources"]) or "none read"))
        stale = f" (may be old: {power['i2c_errors']} errors on the bus to the USB-C chip)" if power["pd_state"] == records.PD_STATE_BUS_ERROR or power["i2c_errors"] else ""
        kv.append(("Supply advertises without a contract", records.type_c_current_text(power["type_c_current"]) + stale))
        kv.append(("Power Delivery messages since start-up", str(power["messages_received"])))
        kv.append(("Power-good", f"{'high' if power['power_good'] else 'LOW'}, {power['power_good_drops']} drops, {power['hard_resets']} hard resets since start-up"))
        kv.append(("Current now", f"{power['supply_ma']} mA (the arena's own monitor, not calibrated)" if power["current_fresh"] else "no current reading"))
    return f'<div class="card">{_kv(kv)}</div>' if kv else ""


def _panels_cards(state: dict) -> str:
    inv = state.get("inventory")
    if not inv:
        return ""
    fw = state.get("fw") or {}
    identity = state.get("identity") or {}
    tail = {r["panel"]: r for r in (state.get("tail") or {}).get("rows", [])}
    crc = records.panel_fingerprints(inv)
    out = []
    w = out.append
    cols = fw.get("cols") or 10
    w(f'<div class="card"><div class="arena" style="grid-template-columns:repeat({int(cols)},1fr)">')
    cols_n = max(1, int(cols))
    entries = inv["entries"]
    by_row = [entries[i : i + cols_n] for i in range(0, len(entries), cols_n)]
    for e in [e for row in reversed(by_row) for e in row]:  # row 0 is the bottom of the arena: draw it last
        n = e["panel"]
        if e["status"] not in records.PANEL_PRESENT:
            w(f'<div class="slot absent"><b>{n}</b><br>empty</div>')
            continue
        rec = identity.get(n)
        whole = bool(rec and rec["scan"] and rec["trig"] and rec["id"])
        mark = "✓" if whole and n in crc else "!"
        t = tail.get(n)
        temp = f"{t['temp_c']:.0f} °C" if t and t["temp_c"] is not None else "no temperature"
        fwtext = f"fw {crc[n]:08X}" if n in crc else "fw not read"
        title = e["status_name"].replace("_", " ")
        w(f'<div class="slot" title="{esc(title)}"><b>{n}</b> {mark}<br>{esc(temp)}<br>{esc(fwtext)}</div>')
    w("</div>")
    w(
        '<p class="note">One row of the grid per row of panels, the bottom row of the arena at the bottom (as G6 Studio draws it). Dashed = no panel answered. '
        "✓ = the panel answered, and its firmware fingerprint and identity were read. ! = something was not read.</p></div>"
    )
    groups: dict[int, list[int]] = {}
    for n, value in crc.items():
        groups.setdefault(value, []).append(n)
    if groups:
        w(f'<div class="card"><table><tr><th>Firmware image (fingerprint)</th><th>Against the controller\'s reference ({inv["ref_crc32"]:08X})</th><th>Panels</th></tr>')
        for value, members in groups.items():
            states = sorted({e["status_name"].replace("fw_", "firmware ").replace("_", " ") for e in inv["entries"] if e["panel"] in members})
            w(f"<tr><td>{value:08X}</td><td>{esc(', '.join(states))}</td><td>{esc(', '.join(str(m) for m in sorted(members)))}</td></tr>")
        w('</table><p class="note">The controller took these fingerprints when it started. A panel that got new firmware since then shows its old one until the controller restarts.</p></div>')
    present = [e["panel"] for e in inv["entries"] if e["status"] in records.PANEL_PRESENT]
    if present and (identity or tail):
        w(
            '<div class="card"><table class="small"><tr><th class="n">Panel</th><th class="n">Temperature</th><th>Chip id</th><th>Label</th>'
            "<th>Standard table (ns)</th><th>Triggered table (ns)</th><th>Trigger edge</th><th>Checksum</th></tr>"
        )
        for n in present:
            rec = identity.get(n) or {}
            ident, scan, trig = rec.get("id"), rec.get("scan"), rec.get("trig")
            t = tail.get(n)
            label = "–"
            if ident:
                label = f"type {ident['type']}, serial {ident['serial']}" + (f", {ident['date_iso']}" if ident["date_iso"] else "") if ident["has_label"] else "none"
            cells = [
                f"{t['temp_c']:.1f} °C" if t and t["temp_c"] is not None else "–",
                ident["chip_id"] if ident else "–",
                label,
                " ".join(str(x) for x in scan["active_windows"]) if scan else "–",
                " ".join(str(x) for x in trig["windows"]) if trig else "–",
                ("rising" if trig["rising_edge"] else "falling") if trig else "–",
                ident["checksum_hex"] if ident else "–",
            ]
            w(f'<tr><td class="n">{n}</td><td class="n">{esc(cells[0])}</td>' + "".join(f"<td>{esc(c)}</td>" for c in cells[1:]) + "</tr>")
        w('</table><p class="note">– = not read in this run.</p></div>')
    return "\n".join(out)


def judged_rows(state: dict) -> int | None:
    """The rows the run judged its panels against (state["shape"], worked out by the Arena
    shape check): the rows the tester named, else the rows in which the scan found panels.
    None when the shape is not known, or when the tester named more rows than the controller
    drives (then no check judged against them)."""
    shape = state.get("shape") or {}
    if not shape.get("fitted") or not shape.get("cols") or shape["fitted"] > shape["driven"]:
        return None
    return shape["fitted"]


def fitted_positions(state: dict, inv: dict) -> int | None:
    """The number of positions in the judged rows, or None when those rows are not known or
    do not fit the inventory."""
    rows = judged_rows(state)
    if rows is None:
        return None
    n = rows * state["shape"]["cols"]
    return n if n <= inv["panel_count"] else None


def _display_said(meta: dict, state: dict) -> str:
    """Three separate facts: what was allowed, what was sent, and whether its end was confirmed."""
    if not meta.get("display"):
        return "not allowed (--display): the script showed no frame"
    n = meta.get("display_commands", 0)
    if not n:
        return "allowed, and the script sent no display command (the display checks say why)"
    left_on = state.get("display_left_on") or state.get("own_display")
    end = "THE END OF THE LAST DISPLAY WAS NOT CONFIRMED" if left_on else "the controller confirmed that the last display ended"
    if not left_on and state.get("unasked_traffic"):
        # A run with replies that nobody waited for: another program talks to the controller.
        # It can have started a display after the record that said "no display runs", and
        # that record can have been one of its replies (a request number is one of 255).
        end = "a reply said that the last display ended; this run also had replies or bytes that no request waited for, so that reply is not sure"
    return f"allowed: the script sent {n} display commands, and {end}"


def _query_said(meta: dict, state: dict) -> str:
    if not meta.get("panel_query"):
        return "not allowed (--panel-query): the script started no scan of the panels"
    scan = state.get("panel_scan")
    if scan == "started":
        return "allowed, and the controller started the scan. Before it, the controller turned its outputs off, as Stop does: a level on Analog Out, an Analog Out table and PWM ended"
    if scan == "analog out":
        return "allowed. THE CONTROLLER DID NOT START THE SCAN: IT COULD NOT SWITCH ANALOG OUT OFF, WHICH MAY STILL BE ON (see Panel identity)"
    if scan == "refused":
        return "allowed. The controller refused the scan, and changed no output for it (see Panel identity)"
    return "allowed. The script sent no scan command in this run (see Panel identity)"


def _kit_said(meta: dict, state: dict) -> str:
    if not meta.get("kit"):
        return "not allowed (--kit): the script drove no output"
    if state.get("outputs_left_on") or state.get("own_outputs"):
        return "allowed (the kit without an AD3). THE SCRIPT COULD NOT CONFIRM THAT ITS OUTPUTS ARE OFF"
    if state.get("restarted"):
        return "allowed (the kit without an AD3). THE CONTROLLER RESTARTED DURING THE RUN: a controller starts with Digital IO 1 as an output, and a check may have made the ports inputs after the restart. What they are now was not read (see Digital IO roles, end of run)"
    if state.get("ports_end_failed"):
        # a port was not as the script left it, or could not be read, or a role did not read back: this line claims no state
        return "allowed (the kit without an AD3). THE LAST CHECK OF THE PORTS FAILED: what the Digital IO ports and Analog Out are now is in that check, not here (see Digital IO roles, end of run)"
    # Digital IO 1 and 2: the last check of the ports gives them the roles of the start again.
    found = state.get("ports_found") or {}
    other = [r for r in found.get("roles", []) if r.get("role_code") != records.ROLE_IN]
    changed = state.get("ports_changed")  # a command that sets a role or a direction was written (checks.Context.ask): a reading alone is no change
    stopped = state.get("link_failed")
    if stopped:
        # every kit check ended with the ports read back; after a fault of the run nothing says that they are still so
        what = "Digital IO 3 and 4 were inputs, Analog Out was at 0 V, and Digital IO 1 and 2 had the roles of the start of the run again" if state.get("ports_back") else "all four Digital IO ports were inputs and Analog Out was at 0 V"
        roles = " DIGITAL IO 1 AND 2 WERE NOT PUT BACK TO THE ROLES OF THE START OF THE RUN (see Digital IO roles, end of run)" if other and changed and not state.get("ports_back") else ""
        if state.get("kit") is None:
            return "allowed (the kit without an AD3); the cabling check did not finish, so nothing more was driven." + roles
        return f"allowed (the kit without an AD3): {what}, when the script last read them. The run had a fault ({stopped}), so that is not confirmed for the end of the run." + roles
    if state.get("ports_back"):
        roles = " Digital IO 1 and 2 have the roles of the start of the run again (see Digital IO roles, end of run)"
    elif other and changed:
        roles = " DIGITAL IO 1 AND 2 WERE NOT PUT BACK TO THE ROLES OF THE START OF THE RUN (see Digital IO roles, end of run)"
    else:
        roles = ""
    if state.get("kit") is None:
        return "allowed (the kit without an AD3); the cabling check did not finish, so nothing more was driven." + roles
    if state.get("ports_back"):
        return "allowed (the kit without an AD3): Digital IO 3 and 4 were left as inputs and Analog Out at 0 V." + roles
    return "allowed (the kit without an AD3): all four Digital IO ports were left as inputs and Analog Out at 0 V." + roles


def build_html(meta: dict, cat: dict, results: dict, trace: list, state: dict | None = None) -> str:
    """meta: rig, by, when, link, simulated, board, rows, have (list), script (version text).
    state: what the checks read (checks.Context.state); the tiles and the cards come from it."""
    state = state or {}
    built = [c for c in cat["checks"] if c["id"] in results]
    planned = [c for c in cat["checks"] if c["id"] not in results]
    n = counts(results)
    out = []
    w = out.append
    w("<!DOCTYPE html>")
    w(f'<html lang="en"><head><meta charset="utf-8"><title>Arena bring-up report: {esc(meta["rig"])}, {esc(meta["when"])}</title>')
    w('<meta name="viewport" content="width=device-width, initial-scale=1">')
    w(f"<style>{CSS}</style></head><body><main>")
    board = (state.get("mode") or {}).get("board_name")
    what = f"Arena {board}" if board else "G6 arena"
    w("<h1>Arena bring-up report</h1>")
    w(f'<p class="sub">{esc(what)}, rig "{esc(meta["rig"])}", on {esc(meta["link"])}, measured {esc(meta["when"])} by {esc(meta["by"])}. Third version of the bring-up.</p>')
    if meta["simulated"]:
        w(
            '<div class="card sim"><strong>Simulated controller.</strong> This run did not touch an arena. '
            "It shows what the bring-up does and what the report looks like. It says nothing about real hardware.</div>"
        )

    if state.get("display_left_on"):
        w(
            f'<div class="card">{badge(FAIL)} &nbsp;<strong>The arena may still show light.</strong> The script could not confirm that its own display stopped. '
            "Switch the arena's power off and on.</div>"
        )

    if state.get("outputs_left_on") or state.get("own_outputs"):
        w(
            f'<div class="card">{badge(FAIL)} &nbsp;<strong>An output may still be driven.</strong> The script could not confirm that Analog Out is at 0 V '
            "and that all four Digital IO ports are inputs. Switch the arena's power off and on before you connect anything else to these connectors.</div>"
        )

    if state.get("mode_left") or state.get("own_mode"):
        w(
            f'<div class="card">{badge(FAIL)} &nbsp;<strong>The controller may not be in Standard mode.</strong> The script changed the operating mode or the refresh rate '
            "and could not confirm that Standard is selected again. Select Standard in Arena Studio, or restart the controller.</div>"
        )

    if state.get("pwm_period_found") is not None:
        w(
            f'<div class="card">{badge(CHECK)} &nbsp;<strong>The PWM period of Digital IO 3 and 4 may be changed.</strong> It was {esc(str(state["pwm_period_found"]))} us before the PWM check, '
            "and the script could not set it back. Both duties are 0 when the ports are inputs. Set the period with the duty, or restart the controller.</div>"
        )

    # ── 1. the summary: tiles, then the checklist ──
    w(f'<div class="tiles">{"".join(_tiles(meta, cat, results, state))}</div>')
    w('<h2 id="checklist">Checklist</h2><div class="card">')
    w(
        f'<p>{badge(PASS)} {n[PASS]} &nbsp; {badge(FAIL)} {n[FAIL]} &nbsp; {badge(CHECK)} {n[CHECK]} &nbsp; {badge(NOT_RUN)} {n[NOT_RUN]}</p>'
        '<p class="note">PASS: the check ran and what proves it was seen. FAIL: it ran and the proof was not seen. '
        "CHECK: it ran, and a person has to decide. NOT RUN: it could not run; the reason is given.</p>"
    )
    w("<table>")
    group = None
    for c in built:
        if c["group"] != group:
            group = c["group"]
            w(f'<tr class="grp"><td colspan="3">{esc(cat["groups"][group])}</td></tr>')
        r = results[c["id"]]
        w(f'<tr><td style="width:96px">{badge(r.status)}</td><td style="width:210px"><a href="#{esc(c["id"])}">{esc(c["function"])}</a></td><td>{esc(r.summary)}</td></tr>')
    w("</table></div>")

    # ── 2. what to do next ──
    todo = [c for c in built if results[c["id"]].status in (FAIL, CHECK)]
    w('<h2 id="next">What to do next</h2>')
    stopped = state.get("link_failed")
    if stopped:
        if meta.get("simulated"):
            head, tail = "A fault that stops a run on a real controller.", "The simulated controller went on, so the checks after it are shown."
        else:
            head, tail = "The run was stopped early.", "The script sent no more commands after that (only Stop, its outputs off and Standard again, each when the script had set it), so this is not a whole run."
        w(
            f'<div class="card">{badge(FAIL)} &nbsp;<strong>{head}</strong> {esc(stopped[:1].upper() + stopped[1:])}. {tail} '
            "Check the cable, close every other program that uses the arena, stop any display, then run again.</div>"
        )
    elif not todo:
        w('<div class="card">Nothing failed and nothing needs a decision.</div>')
    for c in todo:
        r = results[c["id"]]
        w(f'<div class="card">{badge(r.status)} &nbsp;<strong>{esc(c["function"])}.</strong> {esc(r.summary)}')
        if c["means"]:
            w(f'<p class="note">{rich(c["means"])}</p>')
        w("</div>")

    # ── 3. what was read: controller and power, panels ──
    card = _controller_card(meta, state)
    if card:
        w('<h2 id="controller">Controller and power</h2>')
        w(card)
    cards = _panels_cards(state)
    if cards:
        w('<h2 id="panels">Panels</h2>')
        w(cards)

    # ── 4. every check: what it is, what proves it, what the result means ──
    w('<h2 id="detail">The checks, one by one</h2>')
    for c in built:
        r = results[c["id"]]
        w(f'<div class="card" id="{esc(c["id"])}"><h3>{badge(r.status)} &nbsp;{esc(c["function"])}</h3>')
        w(f"<p><strong>{esc(r.summary)}</strong></p>")
        if c["what"]:
            w(f"<h4>What it is</h4><p>{rich(c['what'])}</p>")
        w(f"<h4>What the script does</h4><p>{rich(c['script'])}</p>")
        if c["user"]:
            w(f"<h4>What you do or see</h4><p>{rich(c['user'])}</p>")
        w(f"<h4>What proves it</h4><p>{rich(c['proof'])}</p>")
        if c["means"]:
            w(f"<h4>What the result means</h4><p>{rich(c['means'])}</p>")
        if r.details:
            w("<h4>What was read</h4>")
            w(_kv(r.details))
        if r.table and r.table.get("rows"):
            w(f"<details><summary>The values, as a table ({len(r.table['rows'])} rows)</summary>{_data_table(r.table)}</details>")
        for note in r.notes:
            if "\n" in note:
                w(f"<pre>{esc(note)}</pre>")
            else:
                w(f'<p class="note">{esc(note)}</p>')
        extra = f"Commands: {c['commands']}. Equipment: {c['equipment']}."
        if c["firmware_note"]:
            extra += " " + c["firmware_note"]
        w(f'<p class="note">{rich(extra)}</p></div>')

    # ── 5. not covered ──
    w('<h2 id="planned">Not covered by this report</h2><div class="card">')
    w(
        f'<p>{len(planned)} checks are planned and are not in this version of the script. '
        "A star marks a check that does something the web page does not do.</p>"
        + "".join(
            f"<p>{esc(cat['runs'][run]['title'])}, {'with' if kit == 'ad3' else 'without'} an AD3: "
            f"{run_seconds(cat, run, kit)['total'] / 60:.1f} minutes when every check is built (limit {cat['runs'][run]['minutes']}).</p>"
            for run, kit in (("quick", "ad3"), ("quick", "plain"), ("extended", "ad3"))
            if cat.get("runs", {}).get(run)
        )
        + '<p class="note">The cabled checks use one test kit, connected once: `pixi run bringup -- --cabling` shows it.</p>'.replace("`pixi run bringup -- --cabling`", "<code>pixi run bringup -- --cabling</code>")
    )
    w('<table class="small"><tr><th>Function</th><th>What the script will do</th><th>Needs</th><th>Time in the run</th></tr>')
    group = None
    for c in planned:
        if c["group"] != group:
            group = c["group"]
            w(f'<tr class="grp"><td colspan="4">{esc(cat["groups"][group])}</td></tr>')
        star = " ★" if c["fills_in"] else ""
        w(f"<tr><td>{esc(c['function'])}{star}</td><td>{rich(c['script'])}</td><td>{esc(c['equipment'])}</td><td>{esc(run_text(c))}</td></tr>")
    w("</table></div>")

    # ── 6. this run, and the commands sent ──
    w('<h2 id="rig">This run</h2><div class="card">')
    w(
        _kv(
            [
                ("Rig", meta["rig"]),
                ("Run by", meta["by"]),
                ("Date and time", meta["when"]),
                ("Controller on", meta["link"]),
                ("Board named by the tester", meta.get("board") or "not named"),
                ("Panel rows named by the tester", meta.get("rows") or "not named"),
                ("Equipment the tester has", ", ".join(meta.get("have") or []) or "none named"),
                ("Panel identity query", _query_said(meta, state)),
                ("Display checks", _display_said(meta, state)),
                ("Test kit checks", _kit_said(meta, state)),
                ("Script", meta.get("script") or ""),
                ("Python interface", meta.get("interface") or "not known"),
            ]
        )
    )
    unsent = sum(1 for t in trace if t.get("sent") is False)
    not_sent = f" ({unsent} of them not sent)" if unsent else ""
    w(f"<details><summary>Commands: {len(trace)} requests and replies{not_sent} (for troubleshooting)</summary><pre>")
    i = 0
    while i < len(trace):
        t = trace[i]
        back = "(not sent)" if t.get("sent") is False else t["rx"] or "(no reply)"
        if t.get("error"):
            back += f"\n            ! {t['error']}"
        w(esc(f"{t['t']:8.3f} s  {t['what']}\n            > {t['tx']}\n            < {back}"))
        i += 1
        # A run of requests of one kind that went well (the blocks of a file) is one line here.
        # Each of them is in trace.jsonl and in bringup.json.
        j = i
        while t.get("many") and j < len(trace) and trace[j].get("many") and trace[j]["what"] == t["what"] and not trace[j].get("error"):
            j += 1
        if j - i >= 3:
            w(esc(f"{trace[i]['t']:8.3f} s  {t['what']}: {j - i} more requests of this kind, the last at {trace[j - 1]['t']:.3f} s (each one is in trace.jsonl)"))
            i = j
    w("</pre></details></div>")
    w("</main></body></html>")
    return "\n".join(out)


# ── hardware record ──────────────────────────────────────────────────────────────────────


def _yaml_scalar(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    # Quote everything that is not a plain word, so no value is read as another type.
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.\-]*", s) and s.lower() not in ("true", "false", "null", "yes", "no", "on", "off"):
        return s
    return json.dumps(s, ensure_ascii=False)  # a double-quoted YAML string: quotes, backslashes and line breaks escaped


def to_yaml(value, indent: int = 0) -> str:
    """A small YAML writer for dicts, lists and scalars (no PyYAML in this environment)."""
    pad = "  " * indent
    lines = []
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, dict) and v:
                lines.append(f"{pad}{k}:")
                lines.append(to_yaml(v, indent + 1))
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                lines.append(f"{pad}{k}:")
                for item in v:
                    body = to_yaml(item, indent + 2).splitlines()
                    lines.append(f"{pad}  - {body[0].strip()}")
                    lines.extend(body[1:])
            elif isinstance(v, list):
                lines.append(f"{pad}{k}: [" + ", ".join(_yaml_scalar(x) for x in v) + "]")
            elif isinstance(v, dict):
                lines.append(f"{pad}{k}: {{}}")
            else:
                lines.append(f"{pad}{k}: {_yaml_scalar(v)}")
    return "\n".join(lines)


RUN_UTC_FORMAT = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z"  # the one layout of run_utc: sorts as text
RECORD_SCHEMA = 1  # raise when a key changes its meaning; an older script never replaces a newer record
FINGERPRINTED = records.PANEL_FINGERPRINTED
PRESENT = records.PANEL_PRESENT
RECORD_KIND = "g6-rig-hardware"  # the first key of every record: what the file is


def record_complete(state: dict) -> bool:
    """True when the record holds everything this version reads: the controller's id and
    build, the panels found, a firmware fingerprint and the identity of every one of them,
    with the panels unchanged during the run."""
    inv = state.get("inventory")
    if not (state.get("connected") and state.get("fw") and inv and state.get("identity_complete")):
        return False
    if not records.is_mac((state.get("info") or {}).get("mac")) or not records.is_commit(state["fw"].get("sha")):
        return False  # a build that reads `unknown`, or no usable address: not traceable
    if state.get("trace_lost"):
        return False  # the log of this run's commands is not whole
    fw = state["fw"]
    if fw.get("rows_setting") and fw["rows"] * fw["cols"] != inv["panel_count"]:
        return False  # the rows in use and the positions of the inventory do not fit each other
    crc = records.panel_fingerprints(inv)
    if not inv["flags"] & records.INVENTORY_FLAGS["presence_valid"]:
        return False  # the controller does not vouch for its own panel scan
    return all(e["panel"] in crc for e in inv["entries"] if e["status"] in PRESENT)


def hardware_record(meta: dict, state: dict) -> dict:
    """The rig's hardware record, from what the checks read. Keys follow plan section 5."""
    fw = state.get("fw") or {}
    info = state.get("info") or {}
    mode = state.get("mode") or {}
    inv = state.get("inventory")
    identity = state.get("identity") or {}
    rec: dict = {
        "kind": RECORD_KIND,
        "schema": RECORD_SCHEMA,
        "rig": meta["rig"],
        "written": meta["when"],
        "written_by": meta["by"],
        "script": meta.get("script"),
        "run": meta.get("run"),
        "run_utc": meta.get("run_utc"),  # when the run started, in UTC: the order of two runs
        # complete = everything this record holds was read. It does not say the arena is good:
        # checks_failed lists the checks of this run that failed.
        "complete": record_complete(state),
        "checks_failed": list(meta.get("failed") or []),
        "simulated": bool(meta["simulated"]),
        "board": mode.get("board_name") or meta.get("board") or "unknown",
        "board_source": "firmware" if mode.get("board_name") else ("tester" if meta.get("board") else "unknown"),
        "rows": fw.get("rows"),  # the rows in use (the controller's setting)
        "columns": fw.get("cols"),
        # the rows the run judged against: named by the tester, else the rows in which the scan
        # found panels (a row without power looks the same as a row that is not fitted)
        # null when the run could not judge against rows (the scan was not valid, the rows with
        # panels were not the first ones, or the tester named more rows than are driven)
        "rows_fitted": judged_rows(state),
        "rows_fitted_from": ("tester" if (state.get("shape") or {}).get("named") else "scan") if judged_rows(state) else None,
        "rows_named": (state.get("shape") or {}).get("named") or meta.get("rows"),  # by the tester; null when not named
        "rows_with_panels": (state.get("shape") or {}).get("found"),  # by the scan at the start of the run; null when not decided
        "controller": {
            "id": info.get("mac"),
            "firmware_commit": fw.get("sha"),
            "firmware_date": fw.get("date"),
            "firmware_branch": fw.get("branch"),
            "firmware_changed_code": fw.get("dirty"),
            "features": [name for name, bit in records.FEATURE.items() if records.has_feature(info, bit)],
            "metronome_hz": mode.get("metronome_hz"),
        },
    }
    if inv:
        rec["positions"] = inv["panel_count"]
        # the image the controller compares with; null when it has none on its SD card
        rec["panel_firmware_reference"] = f"{inv['ref_crc32']:08X}" if records.reference_present(inv) else None
        rec["panel_firmware_bytes"] = inv["fp_len"]  # how much of each panel's flash the fingerprint covers
        rec["panel_firmware_compared"] = "whole image" if records.fingerprints_whole_image(inv) else "first 64 KiB only"
        # Missing = no panel at a position of the rows the run judged against (rows_fitted).
        # The positions of the rows beyond them are listed apart: they are driven and empty.
        # When the judged rows are not known (positions_fitted is null), every position
        # without a panel is listed as missing.
        fit = fitted_positions(state, inv)
        rec["positions_fitted"] = fit
        rec["panels_missing"] = [e["panel"] for e in inv["entries"] if e["status"] not in PRESENT and (not fit or e["panel"] <= fit)]
        rec["positions_beyond_fitted_rows"] = [e["panel"] for e in inv["entries"] if fit and e["panel"] > fit and e["status"] not in PRESENT]
        # The fingerprints are the controller's, taken when it started (not by this run).
        rec["panel_firmware_read"] = "by the controller at its start-up"
        crc = records.panel_fingerprints(inv)
        panels = []
        for e in inv["entries"]:
            if e["status"] not in PRESENT:
                continue
            # firmware is null when the fingerprint was not taken or failed; firmware_state says which.
            p: dict = {
                "panel": e["panel"],
                "firmware": f"{crc[e['panel']]:08X}" if e["panel"] in crc else None,
                "firmware_state": e["status_name"],
            }
            ident = identity.get(e["panel"])
            if ident:
                if ident["id"]:
                    p["chip_id"] = ident["id"]["chip_id"]
                    p["checksum"] = ident["id"]["checksum_hex"]
                    if ident["id"]["has_label"]:
                        p["label_type"] = ident["id"]["type"]
                        p["label_serial"] = ident["id"]["serial"]
                        p["label_date"] = ident["id"]["date_iso"]
                if ident["scan"]:
                    p["standard_table_ns"] = ident["scan"]["active_windows"]
                if ident["trig"]:
                    p["triggered_table_ns"] = ident["trig"]["windows"]
                    p["trigger_edge"] = "rising" if ident["trig"]["rising_edge"] else "falling"
            panels.append(p)
        rec["panels"] = panels
    rec["calibration"] = {"analog_in": None}
    rec["equipment"] = list(meta.get("have") or [])
    return rec


def hardware_yaml(meta: dict, state: dict) -> str:
    head = (
        "# G6 rig hardware record. Written by the bring-up (`pixi run bringup`). Do not edit by hand:\n"
        "# run the bring-up again. A null value was not read; it does not mean the part is absent.\n"
        "# calibration.analog_in is empty until the check that calibrates is built (the calibration check\n"
        "# of this version only reads the stored record, and says what it found in the report).\n"
    )
    return head + to_yaml(hardware_record(meta, state)) + "\n"


def read_record_keys(text: str) -> dict:
    """The kind, the schema number and the controller id of a record this module wrote.
    Missing keys come back as None. (No YAML reader in this environment; the writer's layout
    is fixed.)"""
    nothing = {"kind": None, "schema": None, "controller_id": None, "run": None, "run_utc": None}
    if any(len(re.findall(rf"^{key}:", text, re.M)) > 1 for key in ("kind", "schema", "run", "run_utc", "controller")):
        return nothing  # a key twice: not a file this module wrote
    kind = re.search(r"^kind:\s*(\S+)\s*$", text, re.M)
    schema = re.search(r"^schema:\s*(\d+)\s*$", text, re.M)

    def quoted(key: str) -> str | None:
        m = re.search(rf"^{key}:\s*\"?([^\"\n]*)\"?\s*$", text, re.M)
        return m.group(1).strip() if m and m.group(1).strip() not in ("", "null") else None

    ctrl = re.search(r"^controller:\n((?:  .*\n?)+)", text, re.M)
    ids = re.findall(r"^  id:\s*\"?([^\"\n]*)\"?\s*$", ctrl.group(1), re.M) if ctrl else []
    if len(ids) > 1:
        return nothing  # two controller ids: which one is meant cannot be known
    value = ids[0].strip() if ids else None
    return {
        "kind": kind.group(1) if kind else None,
        "schema": int(schema.group(1)) if schema else None,
        "controller_id": None if value in (None, "", "null") else value,
        "run": quoted("run"),
        # only the one layout counts: anything else cannot be compared as text
        "run_utc": quoted("run_utc") if re.fullmatch(RUN_UTC_FORMAT, quoted("run_utc") or "") else None,
    }


# ── the check table for review ───────────────────────────────────────────────────────────


def _cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def check_table_md(cat: dict) -> str:
    """The catalog as one Markdown table: one row per check."""
    lines = [
        "| # | Function | What the script does | What the user does or sees | What proves it | Equipment | Alone or person | Time in the run | Commands | Firmware | Marks |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    group = None
    for i, c in enumerate(cat["checks"], 1):
        if c["group"] != group:
            group = c["group"]
            lines.append(f"| | **{_cell(cat['groups'][group])}** | | | | | | | | | |")
        marks = []
        if c["fills_in"]:
            marks.append("fills in for the page")
        if c["writes"]:
            marks.append("stores")
        marks.append("built" if c["built"] else "planned")
        fw = c["firmware"]
        if c["firmware_note"]:
            fw += ". " + c["firmware_note"]
        lines.append(
            "| "
            + " | ".join(
                _cell(x)
                for x in (i, c["function"], c["script"], c["user"] or "nothing", c["proof"], c["equipment"], c["who"], run_text(c), c["commands"], fw, ", ".join(marks))
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def run_plan_text(cat: dict) -> str:
    """The two runs and the two kits as plain text: what is connected to what, and how long
    each run takes. Printed by `--cabling`, and the source of the same section in the notes."""
    out = []
    for run, kit in (("quick", "ad3"), ("quick", "plain"), ("extended", "ad3")):
        r, t = cat["runs"][run], run_seconds(cat, run, kit)
        with_kit = "with an AD3" if kit == "ad3" else "without an AD3"
        out.append(f"{r['title']}, {with_kit}: {t['total'] / 60:.1f} minutes ({t['checks']} s of checks, {t['person']} s for the questions and the cables). Limit: {r['minutes']} minutes.")
    out.append("")
    for kit in cat["kits"]:
        out.append(f"{kit['title']}. {kit['text']}")
        out.append(f"  You need: {kit['needs']}")
        for a, b, why in kit["connect"]:
            out.append(f"    {a:<26} -> {b:<38} {why}")
        out.append("")
    out.append("The kit is connected once, and no cable is moved during a run.")
    out.append("")
    out.append("The kit without an AD3 is used now: give --kit plain, or answer yes to the question at the start.")
    out.append("On a terminal the script first makes all four Digital IO ports inputs and sets Analog Out to 0 V,")
    out.append("reads that back, and only then asks you to connect the kit. With --yes it cannot ask: the kit must")
    out.append("be connected before, and the first thing the script does is the same safe state. A Digital IO port")
    out.append("that an earlier program left as an output drives against the port at the other end of the cable")
    out.append("until then, so connect the kit to an arena that was just switched on, not to one in use.")
    out.append("Between two steps the script makes the driving ports inputs before the other end drives.")
    out.append("")
    out.append("DO NOT CONNECT THE KIT WITH AN AD3 YET. This version of the script does not run its checks.")
    return "\n".join(out) + "\n"
