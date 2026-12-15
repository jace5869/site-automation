"""Grouped temperature tables. Rows stay plain text for email and CSV."""


def number(value):
    return "%g" % value if value is not None else "?"


def margin(sensor):
    """Signed room to warning (critical if warning is absent), on the nearer side."""
    choices = []
    for side in ("high", "low"):
        limit = sensor.get("warn_" + side)
        if limit is None:
            limit = sensor.get("crit_" + side)
        if limit is not None:
            distance = limit - sensor["value"]
            choices.append((distance if side == "high" else -distance, side))
    return min(choices, default=(float("inf"), "high"))


def priority(sensor):
    value = sensor["value"]
    return (("critical", "warning", "unknown", "ok").index(sensor["status"]),
            margin(sensor)[0], -value if value is not None else float("inf"))


def gauge(sensor):
    distance, side = margin(sensor)
    warn, crit = sensor["warn_" + side], sensor["crit_" + side]
    pct = 100 * sensor["value"] / crit if crit is not None and crit > 0 else None
    return {"pct": pct, "warning": 100 * warn / crit if pct is not None and warn is not None else None,
            "room": number(distance) if warn is not None else "?",
            "title_limit": "%s limit, warning %s C, critical %s C" % (side, number(warn), number(crit))}


def section(groups, ontap=False):
    """groups maps a display name to (member name, normalized sensors) pairs."""
    result = {"title": "Temperature", "text": "No temperature sensors read"}
    rows, details, states, tags, gauges = [], [], [], [], []
    for group, members in groups.items():
        ranked = [(name, sorted(sensors, key=priority)) for name, sensors in members if sensors]
        if not ranked:
            continue
        ranked.sort(key=lambda pair: priority(pair[1][0]))
        counts, dots, healthy = {}, [], []
        start = len(rows)
        for name, sensors in ranked:
            lead = sensors[0]
            state = lead["status"]
            counts[state] = counts.get(state, 0) + 1
            if state == "ok":
                healthy.append(sensors)
            reading = number(lead["value"])
            title = "%s · %s · %s C" % (name, lead["name"], reading)
            row = ["", name, "OK" if state == "ok" else state.capitalize(), lead["name"], reading]
            mini = {"columns": ["Sensor", "State", "Reading (C)"], "kinds": ["wrap", "state", "num"],
                    "rows": [], "row_status": []}
            dot = {"title": title, "state": state}
            if ontap:
                bar = gauge(lead)
                gauges.append(bar)
                dot.update(bar)
                row.extend(["%.0f%%" % bar["pct"] if bar["pct"] is not None else "?", bar["room"]])
                mini["columns"].extend(["Warning (C)", "Critical (C)"])
                mini["kinds"].extend(["wrap", "wrap"])
            for sensor in sensors:
                cells = [sensor["name"], sensor["status"], number(sensor["value"])]
                if ontap:
                    for key in ("warn", "crit"):
                        low, high = sensor[key + "_low"], sensor[key + "_high"]
                        cells.append(number(high) if low is None else "low %s / high %s" % (number(low), number(high)))
                mini["rows"].append(cells)
                mini["row_status"].append(sensor["status"])
            rows.append(row)
            details.append(mini)
            states.append(state)
            dots.append(dot)
            tags.append({"ok": state == "ok"})
        noun = {"Shelves": "shelf", "Controllers": "controller"}[group] if ontap else "host"
        plural = "shelves" if noun == "shelf" else noun + "s"
        hottest = max((s["value"] for ss in healthy for s in ss if s["value"] is not None), default=None)
        head = {"name": group, "counts": counts, "dots": dots, "open": len(healthy) != len(ranked),
                "label": "%d %s" % (len(ranked), noun if len(ranked) == 1 else plural)}
        if ontap:
            # Leave space past critical. A low warning can be above 100% of a low critical limit.
            head["scale"] = max([112] + [d["warning"] + 2 for d in dots if d["warning"] is not None])
            for bar in gauges[start:]:
                bar["scale"] = head["scale"]
        tags[start]["head"] = head
        if healthy:
            label = "%d more %s all OK, hottest %s C" % (
                len(healthy), noun if len(healthy) == 1 else plural, number(hottest))
            if head["open"]:
                tags[-len(healthy)]["fold"] = label
            else:
                head["label"] = label.replace(" more ", " ")
    if not rows:
        return result
    columns = ["", "Component" if ontap else "Host", "Status", "Closest sensor" if ontap else "Worst sensor", "Reading (C)"]
    kinds = ["x", "nw", "nw", "wrap", "num"]
    if ontap:
        columns.extend(["Of critical limit", "Margin to warning (C)"])
        kinds.extend(["gauge", "wrap"])
        result["gauges"] = gauges
    result.update(temperature=True, keep_case=True, columns=columns, kinds=kinds, rows=rows, details=details, row_tags=tags, row_status=states,
                  cell_status=[["", "", st] + [""] * (len(columns) - 3) for st in states],
                  text=("Bars and dots show the closest sensor as a percentage of its critical limit. "
                        "Amber marks warning, red marks critical. Open a row for all limits."
                        if ontap else "Each dot shows one host’s worst ESXi sensor state. Open a host for all sensors."))
    for state in ("critical", "warning", "unknown"):
        if state in states:
            result["status"] = state
            break
    return result
