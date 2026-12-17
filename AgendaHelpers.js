// Pure JS helpers for Smart Calendar agenda, pastel chips, upcoming view,
// and top-bar next-event / leave-by pill computation.
// Kept Qt-free so it can be unit-tested directly under Node as well as QML.

var DEFAULT_COLORS = [
  "#7eb6ff",
  "#f598b0",
  "#7bd9a8",
  "#f6cc6e",
  "#c1a3f9",
  "#78d8e6",
  "#f6ab7a",
  "#a8c9f9"
]

function sanitizeText(text, maxLen) {
  var s = String(text || "").replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim()
  if (maxLen && s.length > maxLen) return s.slice(0, maxLen - 1) + "…"
  return s
}

function isHexColor(val) {
  return /^#[0-9a-fA-F]{6}$/.test(String(val || "").trim())
}

function hashString(str) {
  var s = String(str || "")
  var h = 0
  for (var i = 0; i < s.length; i++) {
    h = ((h << 5) - h + s.charCodeAt(i)) | 0
  }
  return Math.abs(h)
}

function eventColor(ev, fallbackHex) {
  if (ev && isHexColor(ev.calendarColor)) return String(ev.calendarColor).toLowerCase()
  if (ev && ev.calendar) {
    return DEFAULT_COLORS[hashString(ev.calendar) % DEFAULT_COLORS.length]
  }
  if (isHexColor(fallbackHex)) return String(fallbackHex).toLowerCase()
  return DEFAULT_COLORS[0]
}

function inkOnColor(hex) {
  var clean = String(hex || "").trim()
  if (!isHexColor(clean)) return "#181a1f"
  var r = parseInt(clean.slice(1, 3), 16)
  var g = parseInt(clean.slice(3, 5), 16)
  var b = parseInt(clean.slice(5, 7), 16)
  var luma = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
  return luma >= 0.52 ? "#181a1f" : "#ffffff"
}

function parseIsoMs(iso) {
  if (!iso) return NaN
  var ms = Date.parse(String(iso))
  return isFinite(ms) ? ms : NaN
}

function isEventNow(ev, nowMs) {
  if (!ev || ev.allDay) return false
  var startMs = parseIsoMs(ev.startIso)
  var endMs = parseIsoMs(ev.endIso)
  if (!isFinite(startMs)) return false
  if (!isFinite(endMs) || endMs <= startMs) endMs = startMs + 30 * 60000
  return nowMs >= startMs && nowMs < endMs
}

function hasEventEnded(ev, nowMs) {
  if (!ev || ev.allDay) return false
  var startMs = parseIsoMs(ev.startIso)
  var endMs = parseIsoMs(ev.endIso)
  if (isFinite(endMs)) return nowMs >= endMs
  if (isFinite(startMs)) return nowMs >= startMs + 60 * 60000
  return false
}

function isCalendarHidden(calName, hiddenList) {
  if (!Array.isArray(hiddenList) || hiddenList.length === 0) return false
  var target = String(calName || "")
  for (var i = 0; i < hiddenList.length; i++) {
    if (String(hiddenList[i]) === target) return true
  }
  return false
}

function visibleEventsForDate(eventsByDate, key, hiddenList) {
  if (!eventsByDate || typeof eventsByDate !== "object") return []
  var raw = eventsByDate[String(key || "")]
  if (!Array.isArray(raw) || raw.length === 0) return []
  if (!Array.isArray(hiddenList) || hiddenList.length === 0) return raw
  var out = []
  for (var i = 0; i < raw.length; i++) {
    var ev = raw[i]
    if (ev && !isCalendarHidden(ev.calendar, hiddenList)) out.push(ev)
  }
  return out
}

function dayChips(events, fallbackHex) {
  if (!Array.isArray(events) || events.length === 0) return []
  var order = []
  var counts = Object.create(null)
  var colors = Object.create(null)
  for (var i = 0; i < events.length; i++) {
    var ev = events[i]
    if (!ev) continue
    var key = String(ev.calendar || "default")
    if (!Object.prototype.hasOwnProperty.call(counts, key)) {
      order.push(key)
      counts[key] = 0
      colors[key] = eventColor(ev, fallbackHex)
    }
    counts[key] += 1
  }
  var chips = []
  if (order.length <= 3) {
    for (var j = 0; j < order.length; j++) {
      var cKey = order[j]
      chips.push({ color: colors[cKey], label: String(counts[cKey]), overflow: false })
    }
  } else {
    for (var k = 0; k < 2; k++) {
      var kKey = order[k]
      chips.push({ color: colors[kKey], label: String(counts[kKey]), overflow: false })
    }
    var rest = 0
    for (var m = 2; m < order.length; m++) rest += counts[order[m]]
    chips.push({ color: "#8c92a4", label: "+" + String(rest), overflow: true })
  }
  return chips
}

function dayHoverPreview(events, travelByKey, maxItems) {
  if (!Array.isArray(events) || events.length === 0) return ""
  var limit = maxItems || 5
  var lines = []
  for (var i = 0; i < Math.min(events.length, limit); i++) {
    var ev = events[i]
    var prefix = ev.allDay ? "• " : (ev.sortKey ? String(ev.sortKey) + " " : "")
    var line = prefix + sanitizeText(ev.title, 34)
    var tr = (travelByKey && ev.travelKey) ? travelByKey[String(ev.travelKey)] : null
    if (tr && tr.kind === "physical" && tr.driveMinutes > 0) {
      line += " (" + Math.round(tr.driveMinutes) + "m)"
    }
    lines.push(line)
  }
  if (events.length > limit) {
    lines.push("+" + String(events.length - limit))
  }
  return lines.join("\n")
}

function pad2(n) {
  return n < 10 ? "0" + n : String(n)
}

function dateKeyFromDate(d) {
  return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate())
}

function addDaysToKey(baseKey, deltaDays) {
  var parts = String(baseKey || "").split("-")
  if (parts.length !== 3) return ""
  var d = new Date(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1, parseInt(parts[2], 10) + deltaDays, 12)
  if (isNaN(d.getTime())) return ""
  return dateKeyFromDate(d)
}

function upcomingGroups(eventsByDate, todayKey, days, hiddenList) {
  var span = days || 14
  var groups = []
  for (var d = 0; d <= span; d++) {
    var key = addDaysToKey(todayKey, d)
    if (!key) continue
    var evs = visibleEventsForDate(eventsByDate, key, hiddenList)
    if (evs.length > 0) {
      groups.push({ dateKey: key, daysAway: d, events: evs })
    }
  }
  return groups
}

function formatHHMM(ms) {
  var d = new Date(ms)
  return pad2(d.getHours()) + ":" + pad2(d.getMinutes())
}

function formatCountdown(mins, t) {
  var m = Math.max(1, Math.round(mins))
  if (m >= 60) {
    var hrs = Math.floor(m / 60)
    var rem = m % 60
    if (rem === 0) return t.inHours.replace("%1", String(hrs)).replace("%2", "0")
    return t.inHours.replace("%1", String(hrs)).replace("%2", String(rem))
  }
  return t.inMin.replace("%1", String(m))
}

function computeBarPill(eventsByDate, travelByKey, todayKey, nowMs, hiddenList, leadMinutes, labels) {
  var empty = { visible: false, text: "", tooltip: "", color: "", urgent: false }
  if (!eventsByDate || !todayKey) return empty

  var t = labels || {
    leaveIn: "Leave %1 (%2m)",
    leaveNow: "Leave now!",
    inMin: "in %1m",
    inHours: "in %1h %2m",
    until: "until %1"
  }

  var showAllToday = Number(leadMinutes) === 0
  var leadMs = showAllToday ? 24 * 3600000 : Math.max(15, Number(leadMinutes) || 60) * 60000

  var todayEvents = visibleEventsForDate(eventsByDate, todayKey, hiddenList)
  var tomorrowKey = addDaysToKey(todayKey, 1)
  var tomorrowEvents = visibleEventsForDate(eventsByDate, tomorrowKey, hiddenList)
  var pool = todayEvents.concat(tomorrowEvents)

  var urgentLeaves = []
  var startingSoon = []
  var ongoing = []
  var laterToday = []
  var tooltipLines = []

  for (var i = 0; i < pool.length; i++) {
    var ev = pool[i]
    if (!ev || ev.allDay) continue
    var startMs = parseIsoMs(ev.startIso)
    if (!isFinite(startMs)) continue
    var endMs = parseIsoMs(ev.endIso)
    if (!isFinite(endMs) || endMs <= startMs) endMs = startMs + 30 * 60000
    if (nowMs >= endMs) continue

    var isToday = i < todayEvents.length
    var tr = (travelByKey && ev.travelKey) ? travelByKey[String(ev.travelKey)] : null
    var isPhysical = Boolean(tr && tr.kind === "physical")
    var leaveMs = (isPhysical && tr.leaveByIso) ? parseIsoMs(tr.leaveByIso) : NaN

    var item = {
      ev: ev,
      tr: tr,
      startMs: startMs,
      endMs: endMs,
      isPhysical: isPhysical,
      leaveMs: leaveMs,
      color: eventColor(ev, "")
    }

    if (isToday) {
      var tip = String(ev.sortKey || formatHHMM(startMs)) + "  " + sanitizeText(ev.title, 36)
      if (isPhysical && tr.leaveBy) {
        tip += "  · " + tr.leaveBy
        if (tr.driveMinutes > 0) tip += " (" + Math.round(tr.driveMinutes) + "m)"
      }
      tooltipLines.push(tip)
    }

    if (nowMs >= startMs && nowMs < endMs) {
      ongoing.push(item)
      continue
    }

    // Check departure countdown first for physical events
    if (isFinite(leaveMs) && nowMs < startMs) {
      var untilLeaveMs = leaveMs - nowMs
      if (untilLeaveMs <= leadMs) {
        urgentLeaves.push(item)
        continue
      }
    }

    var untilStartMs = startMs - nowMs
    if (untilStartMs > 0 && untilStartMs <= leadMs && (isToday || untilStartMs <= 3600000)) {
      startingSoon.push(item)
    } else if (isToday && showAllToday && untilStartMs > 0) {
      laterToday.push(item)
    }
  }

  urgentLeaves.sort(function(a, b) { return a.leaveMs - b.leaveMs })
  startingSoon.sort(function(a, b) { return a.startMs - b.startMs })
  ongoing.sort(function(a, b) { return a.endMs - b.endMs })
  laterToday.sort(function(a, b) { return a.startMs - b.startMs })

  var chosen = null
  var mode = ""
  if (urgentLeaves.length > 0) {
    chosen = urgentLeaves[0]
    mode = "leave"
  } else if (startingSoon.length > 0) {
    chosen = startingSoon[0]
    mode = "soon"
  } else if (ongoing.length > 0) {
    chosen = ongoing[0]
    mode = "now"
  } else if (laterToday.length > 0) {
    chosen = laterToday[0]
    mode = "soon"
  }

  if (!chosen) return empty

  var title = sanitizeText(chosen.ev.title, 22)
  var suffix = ""
  var urgent = false

  if (mode === "leave") {
    var leaveMins = Math.ceil((chosen.leaveMs - nowMs) / 60000)
    if (leaveMins <= 0) {
      suffix = t.leaveNow
      urgent = true
    } else {
      var leaveClock = chosen.tr && chosen.tr.leaveBy ? String(chosen.tr.leaveBy) : formatHHMM(chosen.leaveMs)
      suffix = t.leaveIn.replace("%1", leaveClock).replace("%2", String(leaveMins))
      urgent = leaveMins <= 10
    }
  } else if (mode === "now") {
    suffix = t.until.replace("%1", formatHHMM(chosen.endMs))
    urgent = true
  } else {
    var startMins = Math.ceil((chosen.startMs - nowMs) / 60000)
    suffix = formatCountdown(startMins, t)
    urgent = startMins <= 10
  }

  var activeCount = urgentLeaves.length + startingSoon.length + ongoing.length
  var extra = activeCount > 1 ? (" +" + String(activeCount - 1)) : ""
  var icon = mode === "leave" ? "󰄋 " : "󰃭 "

  return {
    visible: true,
    text: icon + title + " · " + suffix + extra,
    tooltip: tooltipLines.join("\n"),
    color: chosen.color,
    urgent: urgent
  }
}

function isSafeMeetingOrWebUrl(url) {
  var clean = String(url || "").trim()
  return /^https:\/\/[^\s<>"'`\\]+$/.test(clean)
    || /^wemeet:\/\/page\/inmeeting\?meeting_code=[0-9]{9,11}$/.test(clean)
}

function findJoinableMeetingUrl(selectedEvents, todayEvents, travelByKey, nowMs) {
  function urlOf(ev) {
    if (!ev) return ""
    if (ev.meetingUrl && isSafeMeetingOrWebUrl(ev.meetingUrl)) return String(ev.meetingUrl).trim()
    var tr = (travelByKey && ev.travelKey) ? travelByKey[String(ev.travelKey)] : null
    if (tr && tr.meetingUrl && isSafeMeetingOrWebUrl(tr.meetingUrl)) return String(tr.meetingUrl).trim()
    return ""
  }

  // 1. Prefer ongoing or next upcoming meeting today
  if (Array.isArray(todayEvents)) {
    for (var i = 0; i < todayEvents.length; i++) {
      var u1 = urlOf(todayEvents[i])
      if (u1 && isEventNow(todayEvents[i], nowMs)) return u1
    }
    for (var j = 0; j < todayEvents.length; j++) {
      var u2 = urlOf(todayEvents[j])
      if (u2 && !hasEventEnded(todayEvents[j], nowMs)) return u2
    }
  }
  // 2. Fallback to first meeting on selected day
  if (Array.isArray(selectedEvents)) {
    for (var k = 0; k < selectedEvents.length; k++) {
      var u3 = urlOf(selectedEvents[k])
      if (u3) return u3
    }
  }
  return ""
}

if (typeof module !== "undefined") {
  module.exports = {
    sanitizeText: sanitizeText,
    isHexColor: isHexColor,
    eventColor: eventColor,
    inkOnColor: inkOnColor,
    parseIsoMs: parseIsoMs,
    isEventNow: isEventNow,
    hasEventEnded: hasEventEnded,
    isCalendarHidden: isCalendarHidden,
    visibleEventsForDate: visibleEventsForDate,
    dayChips: dayChips,
    dayHoverPreview: dayHoverPreview,
    upcomingGroups: upcomingGroups,
    computeBarPill: computeBarPill,
    findJoinableMeetingUrl: findJoinableMeetingUrl
  }
}
