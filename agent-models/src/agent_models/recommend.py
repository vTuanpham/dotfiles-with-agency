"""Task recommendations from comparable published runs and the caller's native controls."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
from shutil import get_terminal_size
from statistics import median
from textwrap import fill
from typing import NamedTuple

from . import comparison, coverage, decision_context, inventory, preferences
from .shortlist import human_duration


class Candidate(NamedTuple):
    priority: tuple
    option: dict
    accounts: list
    fact: dict
    effort: str | None


def allowance(option, info):
    """Show the selected profile separately from windows that name this exact route."""
    accounts = info.get("account_observation", {}).get("quotas", [])
    selected = info.get("inventory", {}).get("account")
    links = {link["account_index"]: link["window_indices"] for link in option.get("allowance_links", [])}
    values = []
    for index, account in enumerate(accounts):
        active = account.get("active") or option["backend"] == "opencode"
        if not (account["account"] == selected if selected else active):
            continue
        windows = []
        for i, window in enumerate(account["windows"]):
            exact = i in links.get(index, ())
            if not exact and window.get("model_ids") is not None:
                continue
            scope = window.get("scope_kind")
            if scope == "workspace Go allowance" and option["billing_route"] != "subscription allowance":
                continue
            if not exact and (scope or "").startswith("Console "):
                continue
            windows.append({**window, "binding": "model" if exact else "profile"})
        values.append({"account": account["account"], "status": account.get("status"),
                       "freshness": account["freshness"], "windows": windows,
                       "refresh": account.get("last_refresh_status") or account.get("refresh_status")})
    return values


def caution(option, accounts):
    fresh = [a for a in accounts if a["freshness"] == "fresh"
             and a["refresh"] in (None, "ok", "not_requested")]
    if option["backend"] == "opencode":
        if inventory.unreviewed_free(option["id"]):
            return "unreviewed free"
        if option["admission"] != "caller allowed":
            if option["billing_route"] in ("pay as you go", "unverified"):
                return "billing unknown"
            if option["billing_route"] == "subscription allowance" and not any(
                    w.get("scope_kind") == "workspace Go allowance" for a in fresh for w in a["windows"]):
                return "Go unconfirmed"
    for account in fresh:
        if (account["status"] == "no Console workspace"
                and option["billing_route"] == "subscription allowance"):
            return "no Go workspace observed"
        for window in account["windows"]:
            if window.get("remaining_percent") == 0 and (
                    window["binding"] == "model" or window.get("scope_kind") in (
                        "account-shared", "workspace Go allowance")):
                return "0% remaining"
    return None


def quality(fact):
    return fact["score"] if fact["direction"] == "higher" else -fact["score"]


def recommend(result):
    focus = result["task_routing"].get("focus_domains", result["domains"]) or ["overall"]
    session = result["decision_context"].get("session", {})
    groups = defaultdict(dict)
    held = Counter()
    for option in result["options"]:
        if option["admission"].startswith("excluded"):
            continue
        backend = option["backend"]
        accounts = allowance(option, result["backends"][backend])
        if reason := caution(option, accounts):
            held[reason] += 1
            continue
        current = session.get("backend") == backend and decision_context.bound(
            option, session.get("model"), backend)
        levels = {level.casefold(): level for level in option["efforts"] or ()}
        for fact in option["evidence"]:
            if (fact["domain"] not in focus or fact["score"] is None
                    or not fact.get("meets_published_bounds", True)):
                continue
            effort = levels.get(fact["effort"])
            if effort is None and (option.get("effort_restriction") or (
                    fact["effort"] and not fact.get("bundled"))):
                continue
            # A second access route to a model is not an independent measurement.
            identity = (coverage.benchmark_key(option), fact["effort"])
            group = groups[comparison.cohort(fact), fact["stale"]]
            priority = (option["admission"] != "caller allowed", not current, effort is None,
                        fact["harness_relation"] is False, fact["harness_relation"] is None,
                        backend, option["id"])
            if identity not in group or priority < group[identity].priority:
                group[identity] = Candidate(priority, option, accounts, fact, effort)

    def order(group):
        sample = next(iter(group.values())).fact
        models = len({key[0] for key in group})
        return (focus.index(sample["domain"]), sample["stale"], models < 2, len(group) < 2,
                not any(item.effort for item in group.values()),
                not any(item.fact["harness_relation"] is True for item in group.values()),
                not any((item.fact["n_runs"] or 1) > 1 for item in group.values()),
                -models, -len(group), sample["source"])

    picks = {}
    missing = []
    group = min(groups.values(), key=order, default={})
    entries = sorted(group.values(), key=lambda item: item.priority)
    cutoff = median(quality(item.fact) for item in entries) if entries else None
    for role, metric in (("Best fit", None), ("Efficient", "cost"), ("Fastest", "seconds")):
        pool = entries
        if metric == "cost":
            pool = [e for e in entries if e.fact["cost"] is not None and e.fact["cost_kind"] != "floor"]
        if metric == "seconds":
            pool = [e for e in entries if e.fact["seconds"] and e.fact["time_basis"] != "response"]
        measured = len(pool)
        if metric:
            pool = [e for e in pool if quality(e.fact) >= cutoff] if measured >= 2 else []
        if not pool:
            missing.append(role)
            continue
        _, option, accounts, winner, effort = min(
            pool, key=lambda e: (e.fact[metric] if metric else 0, -quality(e.fact)))
        key = (option["backend"], option["id"], effort)
        pick = picks.setdefault(key, {
            **{k: option[k] for k in ("backend", "id", "model", "admission",
                                      "billing_route", "privacy_gate")},
            "effort": effort, "allowance": accounts, "reasons": [],
        })
        pick["reasons"].append({"role": role, "settings": measured, "eligible": len(pool),
                                "evidence": winner})
    return {"focus": focus, "picks": list(picks.values()), "missing": missing, "held": dict(held)}


def meter(accounts):
    if not accounts:
        return "quota unknown"
    parts = []
    for account in accounts:
        windows = []
        for w in account["windows"]:
            percent = w.get("remaining_percent")
            reset = w.get("resets")
            windows.append(w["label"] + ("*" if w["binding"] == "model" else "") + " "
                           + (f"{percent:g}%" if percent is not None else "?")
                           + (datetime.fromisoformat(reset).astimezone(UTC).strftime(" reset %d %b %H:%MZ")
                              if reset else ""))
        state = account["freshness"]
        if account["refresh"] not in (None, "ok", "not_requested"):
            state += " · refresh failed"
        value = ", ".join(windows[:3]) or account["status"] or "quota unknown"
        parts.append(f"{account['account']} {state} " + value + (" …" if len(windows) > 3 else ""))
    return " · ".join(parts)


def render(result):
    summary = result["recommendations"]
    routing = result["task_routing"]
    focus = ", ".join(summary["focus"])
    unclear = routing.get("focus_domains") == []
    if unclear:
        focus = "Inferred focus: unclear · overall only"
    lines = [f"{focus}  ·  {len(result['options'])} routes"]
    if unclear:
        lines.append(result["task"])
    quotas = {}
    if summary["picks"]:
        first = summary["picks"][0]["reasons"][0]
        row = first["evidence"]
        run = row["harness_version"] or row["harness"]
        stamp = "read " + (row.get("retrieved") or "undated")[:10]
        scope = [row["domain"], row["source"], run, stamp, "stale" if row["stale"] else ""]
        count = f"{first['settings']} settings" if first["settings"] > 1 else "only measured setting"
        lines.append(" · ".join(filter(None, [*scope, count])))
    for pick in summary["picks"]:
        roles = " + ".join(reason["role"] for reason in pick["reasons"])
        route = pick["backend"] + ":" + pick["id"]
        model = pick["model"]
        if model != pick["id"] and not pick["id"].endswith("/" + model):
            route += " (" + model + ")"
        billing = pick["billing_route"]
        if billing != "unverified" or pick["backend"] == "opencode":
            route += " · " + billing
        row = pick["reasons"][0]["evidence"]
        level = "bundled" if row.get("bundled") else pick["effort"] or "verify effort"
        lines.append(f"{roles:9}  {route} · {level}")
        metric, _, total = row["score_metric"].partition(" [/")
        denominator = "/" + total.removesuffix("]") if total else ""
        metrics = [f"{row['score']:.4g}{denominator} {metric}"]
        if row["cost"] is not None:
            floor = "≥" if row["cost_kind"] == "floor" else ""
            unit = (row["cost_basis"] or "").replace("USD/", "/").replace("published run", "run")
            unit = unit.replace("estimated /", "/") + (" est." if "estimated" in unit else "")
            metrics.append(f"{floor}${row['cost']:.3g}" + (unit if unit.startswith("/") else " " + unit))
        if row["seconds"]:
            metrics.append(human_duration(row["seconds"]) + "/" + row["time_basis"].replace("published ", ""))
        if row["date"]:
            metrics.append(row["date"])
        if row["n_runs"]:
            metrics.append(f"n={row['n_runs']}")
        if row["harness_relation"] is False:
            metrics.append("different harness")
        lines.append("  " + " · ".join(metrics))
        key = route if any(w["binding"] == "model" for a in pick["allowance"]
                           for w in a["windows"]) else pick["backend"]
        quotas[key] = meter(pick["allowance"])
    for key, value in quotas.items():
        lines.append(f"Left · {key} {value}")
    if not summary["picks"]:
        lines.append("No measured fit. Check native controls or keep the current session.")
    elif summary["missing"]:
        lines.append("No comparable measurements for " + ", ".join(summary["missing"]) + ".")
    if summary["held"]:
        lines.append("Held · " + " · ".join(f"{n} {reason}" for reason, n in summary["held"].items()))
    if result["inventory_failures"]:
        lines.append("Unavailable · " + ", ".join(result["inventory_failures"]))
    lines.extend(result["problems"])
    session = result["decision_context"].get("session", {})
    if session.get("model"):
        lines.append("Already running · " + session.get("backend", "") + ":" + session["model"])
    if result["preferences"]:
        notes = [item for item in result["preferences"] if item["source"] == "user"]
        lines.extend(preferences.lines(notes))
        if len(notes) < len(result["preferences"]):
            lines.append("Agent notes · model-guide preferences list")
    if summary["picks"]:
        lines.append("Benchmark only · cost/time picks meet median quality. Verify access.")
    lines.append("Details · --choice ID --backend NAME · --compare · --json")
    width = get_terminal_size().columns
    return "\n".join(fill("".join(c if c.isprintable() else " " for c in line), width=width,
                          subsequent_indent="    ", break_long_words=False, break_on_hyphens=False)
                     for line in lines)
