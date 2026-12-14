/**
 * tjai Gmail Add-on: journal, bookmark, and memory entries from the open
 * email, and its images stashed as captures (docs/addons.md).
 *
 * Shows a card in the Gmail sidebar when viewing emails with .ics attachments
 * or meeting details in the email subject/body.
 * The user clicks "Add to tjai" to create a journal entry on etaverse.com.
 *
 * Install Code.gs and appsscript.json (enables the advanced Gmail service).
 * AI: After editing this file, give the user the Apps Script editor URL to paste it:
 * https://script.google.com/home/projects/18IPT5WjVYnsecm_j9Sv8LSsgbYi9hDM49Pjxc48rWH9tGNLbaN4Fq4jO/edit
 */

var TJAI_API_URL = 'https://etaverse.com/tjai/api/add-journal';
var TJAI_ENTRY_URL = 'https://etaverse.com/tjai/api/add-entry';
var TJAI_CAPTURE_URL = 'https://etaverse.com/tjai/api/add-capture';
var TJAI_CAPTURES_PAGE = 'https://etaverse.com/tjai/captures/';
var CAPTURE_MIN_BYTES = 1024;  // below this an image is a tracking pixel or an icon
var DEFAULT_TIMEZONE = 'America/New_York';

// Country-code TLD → default timezone for sender (when no explicit tz in text).
// Only single-timezone countries. Multi-tz countries (US, CA, AU, BR, RU) omitted.
var COUNTRY_TLD_TZ_ = {
  'ch': 'Europe/Zurich',
  'fr': 'Europe/Paris',
  'uk': 'Europe/London',
  'de': 'Europe/Berlin',
  'it': 'Europe/Rome',
  'es': 'Europe/Madrid',
  'nl': 'Europe/Amsterdam',
  'be': 'Europe/Brussels',
  'se': 'Europe/Stockholm',
  'no': 'Europe/Oslo',
  'dk': 'Europe/Copenhagen',
  'pl': 'Europe/Warsaw',
  'cz': 'Europe/Prague',
  'at': 'Europe/Vienna',
  'jp': 'Asia/Tokyo',
  'kr': 'Asia/Seoul',
  'in': 'Asia/Kolkata',
  'il': 'Asia/Jerusalem',
  'nz': 'Pacific/Auckland',
};

/**
 * Extract default timezone from sender email domain's country TLD.
 * Returns IANA timezone or DEFAULT_TIMEZONE if no match.
 */
function senderTimezone_(fromEmail) {
  if (!fromEmail) return DEFAULT_TIMEZONE;
  var match = fromEmail.match(/@[^>]*\.([a-z]{2})(?:\s*>?\s*)$/i);
  if (match && COUNTRY_TLD_TZ_[match[1].toLowerCase()]) {
    return COUNTRY_TLD_TZ_[match[1].toLowerCase()];
  }
  return DEFAULT_TIMEZONE;
}

// Microsoft Windows timezone names → IANA. This is a finite, documented set
// (https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/default-time-zones).
// Outlook/Exchange calendar invites use these in VTIMEZONE TZID fields.
var WINDOWS_TZ_ = {
  // North America
  'Eastern Standard Time': 'America/New_York',
  'Eastern Daylight Time': 'America/New_York',
  'US Eastern Standard Time': 'America/Indiana/Indianapolis',
  'Central Standard Time': 'America/Chicago',
  'Central Daylight Time': 'America/Chicago',
  'Mountain Standard Time': 'America/Denver',
  'Mountain Daylight Time': 'America/Denver',
  'US Mountain Standard Time': 'America/Phoenix',
  'Pacific Standard Time': 'America/Los_Angeles',
  'Pacific Daylight Time': 'America/Los_Angeles',
  'Alaskan Standard Time': 'America/Anchorage',
  'Hawaiian Standard Time': 'Pacific/Honolulu',
  'Newfoundland Standard Time': 'America/St_Johns',
  'Atlantic Standard Time': 'America/Halifax',
  'Canada Central Standard Time': 'America/Regina',
  'Pacific Standard Time (Mexico)': 'America/Tijuana',
  'Mountain Standard Time (Mexico)': 'America/Chihuahua',
  'Central Standard Time (Mexico)': 'America/Mexico_City',
  // Central/South America
  'SA Pacific Standard Time': 'America/Bogota',
  'SA Eastern Standard Time': 'America/Cayenne',
  'SA Western Standard Time': 'America/La_Paz',
  'E. South America Standard Time': 'America/Sao_Paulo',
  'Central America Standard Time': 'America/Guatemala',
  'Venezuela Standard Time': 'America/Caracas',
  'Argentina Standard Time': 'America/Buenos_Aires',
  'Montevideo Standard Time': 'America/Montevideo',
  // Europe
  'GMT Standard Time': 'Europe/London',
  'Greenwich Standard Time': 'Atlantic/Reykjavik',
  'W. Europe Standard Time': 'Europe/Berlin',
  'Central Europe Standard Time': 'Europe/Budapest',
  'Central European Standard Time': 'Europe/Warsaw',
  'Romance Standard Time': 'Europe/Paris',
  'E. Europe Standard Time': 'Europe/Bucharest',
  'FLE Standard Time': 'Europe/Kiev',
  'GTB Standard Time': 'Europe/Athens',
  'Russian Standard Time': 'Europe/Moscow',
  'Turkey Standard Time': 'Europe/Istanbul',
  'Belarus Standard Time': 'Europe/Minsk',
  // Middle East
  'Israel Standard Time': 'Asia/Jerusalem',
  'Jordan Standard Time': 'Asia/Amman',
  'Middle East Standard Time': 'Asia/Beirut',
  'Arabian Standard Time': 'Asia/Dubai',
  'Arab Standard Time': 'Asia/Riyadh',
  'Iran Standard Time': 'Asia/Tehran',
  // Asia
  'India Standard Time': 'Asia/Kolkata',
  'Sri Lanka Standard Time': 'Asia/Colombo',
  'Nepal Standard Time': 'Asia/Kathmandu',
  'Central Asia Standard Time': 'Asia/Almaty',
  'West Asia Standard Time': 'Asia/Tashkent',
  'Bangladesh Standard Time': 'Asia/Dhaka',
  'SE Asia Standard Time': 'Asia/Bangkok',
  'China Standard Time': 'Asia/Shanghai',
  'Singapore Standard Time': 'Asia/Singapore',
  'Taipei Standard Time': 'Asia/Taipei',
  'W. Australia Standard Time': 'Australia/Perth',
  'Tokyo Standard Time': 'Asia/Tokyo',
  'Korea Standard Time': 'Asia/Seoul',
  'Afghanistan Standard Time': 'Asia/Kabul',
  'Pakistan Standard Time': 'Asia/Karachi',
  'Myanmar Standard Time': 'Asia/Rangoon',
  // Australia / Pacific
  'AUS Eastern Standard Time': 'Australia/Sydney',
  'AUS Central Standard Time': 'Australia/Darwin',
  'Cen. Australia Standard Time': 'Australia/Adelaide',
  'E. Australia Standard Time': 'Australia/Brisbane',
  'Tasmania Standard Time': 'Australia/Hobart',
  'New Zealand Standard Time': 'Pacific/Auckland',
  'Fiji Standard Time': 'Pacific/Fiji',
  'Tonga Standard Time': 'Pacific/Tongatapu',
  'Samoa Standard Time': 'Pacific/Apia',
  // Africa
  'E. Africa Standard Time': 'Africa/Nairobi',
  'South Africa Standard Time': 'Africa/Johannesburg',
  'W. Central Africa Standard Time': 'Africa/Lagos',
  'Egypt Standard Time': 'Africa/Cairo',
  'Morocco Standard Time': 'Africa/Casablanca',
  // Atlantic
  'Azores Standard Time': 'Atlantic/Azores',
  'Cape Verde Standard Time': 'Atlantic/Cape_Verde',
  // UTC
  'UTC': 'Etc/UTC',
  'Coordinated Universal Time': 'Etc/UTC',
  'GMT': 'Etc/GMT'
};

// Months are matched by prefix: any three or more leading characters of a
// month name is that month, so Sep, Sept, Septem and September all resolve.
// Enumerating abbreviations missed the ones people actually write — "Sept"
// was absent, which failed the whole date parse and left the card with no
// event at all.
var MONTH_NAMES_ = ['January', 'February', 'March', 'April', 'May', 'June',
                    'July', 'August', 'September', 'October', 'November', 'December'];

// Three characters is the shortest unambiguous prefix: Mar and May share two.
var MONTH_MIN_CHARS_ = 3;

/**
 * Month index (0-based) for a name or any prefix of it, or undefined.
 */
function monthIndex_(text) {
  var t = String(text || '').toLowerCase().replace(/\.$/, '');
  if (t.length < MONTH_MIN_CHARS_) return undefined;
  for (var i = 0; i < MONTH_NAMES_.length; i++) {
    if (MONTH_NAMES_[i].toLowerCase().indexOf(t) === 0) return i;
  }
  return undefined;
}

// Common timezone abbreviations → IANA.
var TZ_ABBREV_ = {
  'EST': 'America/New_York', 'EDT': 'America/New_York', 'ET': 'America/New_York',
  'CST': 'America/Chicago', 'CDT': 'America/Chicago', 'CT': 'America/Chicago',
  'MST': 'America/Denver', 'MDT': 'America/Denver', 'MT': 'America/Denver',
  'PST': 'America/Los_Angeles', 'PDT': 'America/Los_Angeles', 'PT': 'America/Los_Angeles',
  'UTC': 'Etc/UTC', 'GMT': 'Etc/GMT',
  'CET': 'Europe/Zurich', 'CEST': 'Europe/Zurich'
};

// Every prefix of every month name, longest first, so the alternation takes
// the longest form and never leaves a trailing fragment ("Sept" matching as
// "Sep" left a stray "t" that broke the day group).
var MONTH_PAT_ = (function () {
  var alts = [];
  for (var i = 0; i < MONTH_NAMES_.length; i++) {
    var name = MONTH_NAMES_[i];
    for (var len = name.length; len >= MONTH_MIN_CHARS_; len--) {
      alts.push(name.slice(0, len));
    }
  }
  return alts.join('|');
})();


function getApiKey_() {
  return PropertiesService.getUserProperties().getProperty('TJAI_API_KEY');
}


// ============================================================
// Extraction functions for body-parse fallback (no ICS)
// ============================================================

/**
 * Strip email signature from plain text body.
 * Signatures start with "-- \n" (RFC 3676) or "\n--\n" (common variant).
 * Also catches "---------- Forwarded message" boundaries.
 * Returns body text up to (not including) the signature.
 */
function stripSignature_(text) {
  if (!text) return text;
  // RFC 3676 sig separator: "-- " on its own line (with trailing space)
  // Common variant: "--" on its own line (no trailing space)
  // Handle both \n and \r\n line endings
  var match = text.match(/\r?\n-- ?\r?\n/);
  if (match) return text.substring(0, match.index);
  return text;
}

/**
 * Remove the lines by which a message describes its own transmission: the
 * Gmail attribution ("On <date> ... wrote:"), forwarded and original-message
 * separators, and contiguous runs of mail header lines.
 *
 * Quoted content is kept. A reply usually carries the meeting details inside
 * the quoted original, so discarding the quote loses the event; what has to go
 * is only the timestamps of the messages themselves, which otherwise win the
 * body scan and put the time the mail was sent on the calendar.
 *
 * A lone "Date:" line survives: an announcement that labels its date that way
 * is a meeting detail, and extractDateTime_ deliberately prefers it. Two or
 * more header lines together are a header block.
 */
function stripMailHeaders_(text) {
  if (!text) return text;
  var lines = text.split(/\n/);
  var headerish = /^[\s>]*(?:From|Sent|Date|To|Cc|Bcc|Subject|Reply-To)\s*:/i;
  var separator = /^[\s>]*-{2,}\s*(?:Forwarded message|Original Message)\s*-{2,}\s*$/i;
  var wroteEnd = /\bwrote:\s*$/i;
  var onStart = /^[\s>]*On\b/i;

  var drop = [];
  var i;
  for (i = 0; i < lines.length; i++) drop.push(false);

  for (i = 0; i < lines.length; i++) {
    if (separator.test(lines[i])) { drop[i] = true; continue; }

    // Attribution, which wraps across up to three lines in plain text.
    if (wroteEnd.test(lines[i])) {
      for (var back = 0; back < 3 && i - back >= 0; back++) {
        drop[i - back] = true;
        if (onStart.test(lines[i - back])) break;
      }
      continue;
    }

    if (headerish.test(lines[i])) {
      var j = i, run = 0;
      while (j < lines.length && (headerish.test(lines[j]) || !lines[j].trim())) {
        if (headerish.test(lines[j])) run++;
        j++;
      }
      if (run >= 2) {
        for (var k = i; k < j; k++) if (headerish.test(lines[k])) drop[k] = true;
      }
      i = j - 1;
    }
  }

  var kept = [];
  for (i = 0; i < lines.length; i++) if (!drop[i]) kept.push(lines[i]);
  return kept.join('\n');
}


/**
 * Extract the best Zoom URL from text (location or description).
 * Recognizes zoom.us, *.zoom.us, zoomgov.com, *.zoomgov.com.
 * Preserves full query string including ?pwd= password parameter.
 */
function extractZoomUrl_(text) {
  if (!text) return null;
  var regex = /https?:\/\/[a-zA-Z0-9.-]*(?:zoom\.us|zoomgov\.com)\/[^\s<>"\\]+/gi;
  var matches = text.match(regex);
  if (!matches) return null;
  // Clean Proofpoint URL Defense tracking suffixes (BNL email security)
  // Pattern: __;!!<tracking>$ or __;!!<tracking>$  appended to URLs
  for (var i = 0; i < matches.length; i++) {
    matches[i] = matches[i].replace(/__;!![^]*$/, '');
  }
  // Prefer the URL with query params (has the password)
  for (var i = 0; i < matches.length; i++) {
    if (matches[i].indexOf('?') !== -1) return matches[i];
  }
  return matches[0];
}


/**
 * Extract the first Indico event URL from text.
 * Matches https://indico.DOMAIN/event/ID/ and https://indico.DOMAIN/e/ID
 */
function extractIndicoUrl_(text) {
  if (!text) return null;
  var regex = /https?:\/\/indico\.[a-zA-Z0-9.-]+\/(?:event|e)\/\d+\/?/gi;
  var matches = text.match(regex);
  return matches ? matches[0] : null;
}


/**
 * Extract meeting title. Tries subject first, body as backup.
 * From subject: strips [[list tags]], Re:/Fwd:, and trailing date/time.
 * From body: looks for a line starting with "Subject:" or "Meeting:".
 */
function extractMeetingTitle_(subject, body) {
  if (subject) {
    // Strip mailing list tags like [[List Name]]
    var title = subject.replace(/\[\[[^\]]*\]\]\s*/g, '');
    // Strip Re: Fwd: Fw: prefixes
    title = title.replace(/^(?:Re|Fwd|Fw)\s*:\s*/gi, '');
    // Strip trailing date/time: ", Month DD..." or " Month 24th at ..."
    var trailRegex = new RegExp(',\\s*(?:' + MONTH_PAT_ + ')\\s+\\d.*$', 'i');
    var stripped = title.replace(trailRegex, '');
    if (stripped === title) {
      var trailRegex2 = new RegExp('\\s+(?:' + MONTH_PAT_ + ')\\s+\\d{1,2}(?:st|nd|rd|th)?\\s.*$', 'i');
      stripped = title.replace(trailRegex2, '');
    }
    // European date order: " - Monday 2 March..." or " - 2 March..."
    if (stripped === title) {
      var trailEu = new RegExp('[\\s-]+(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)[,\\s-]+)?\\d{1,2}(?:st|nd|rd|th)?\\s+(?:' + MONTH_PAT_ + ')\\b.*$', 'i');
      stripped = title.replace(trailEu, '');
    }
    title = stripped;
    // Strip trailing prepositions left after date removal ("... on", "... for")
    title = title.replace(/\s+(?:on|for|at|from|-+)\s*$/i, '');
    title = title.trim();
    if (title) return title;
  }

  // Body fallback: look for labeled lines
  if (body) {
    var lines = body.split(/\n/);
    for (var i = 0; i < lines.length; i++) {
      var m = lines[i].match(/^\s*(?:Subject|Meeting|Title)\s*:\s*(.+)/i);
      if (m) {
        var t = m[1].trim();
        if (t) return t;
      }
    }
  }

  return null;
}


/**
 * Extract date and time from text. Tries subject first, body as backup.
 * Looks for patterns like "February 25, 11:00 a.m. (EST)" or
 * "Wednesday, February 25, at 11:00 a.m. (EST)".
 * Returns {timestamp, displayDate, displayTime, tzInfo} or null.
 */
function extractDateTime_(subject, body, msgYear, senderTz, msgDate) {
  var defaultTz = senderTz || DEFAULT_TIMEZONE;
  // Try subject first
  var result = parseDateTimeText_(subject, msgYear, defaultTz, msgDate);
  if (result) return result;

  // Body: prefer lines with "Date" label
  if (body) {
    body = stripMailHeaders_(body);
    var lines = body.split(/\n/);
    for (var i = 0; i < lines.length; i++) {
      if (/^\s*Date/i.test(lines[i])) {
        result = parseDateTimeText_(lines[i], msgYear, defaultTz, msgDate);
        if (result) return result;
      }
    }
    // Fall back to any line in body
    result = parseDateTimeText_(body, msgYear, defaultTz, msgDate);
  }

  // Last: a date written relative to when the message was sent.
  if (!result && msgDate) {
    var texts = [subject, body];
    for (var s2 = 0; s2 < texts.length && !result; s2++) {
      if (!texts[s2]) continue;
      var rel = resolveRelativeDate_(texts[s2], msgDate);
      var relTime = findTimeInText_(normalizeTimeRanges_(texts[s2]));
      if (rel && relTime) {
        result = buildDateTimeResult_(rel.year, rel.month, rel.day,
                                      relTime.hour, relTime.minute,
                                      relTime.tzName || defaultTz);
      }
    }
  }

  return result;
}


var TZ_PAT_ = '(?:\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?)?';


/**
 * Collapse a time range to its start, carrying the meridiem back.
 *
 * "1:00-2:00 PM" names one o'clock in the afternoon, but the am/pm sits on the
 * end of the range, so the start was read bare and came out as 1:00 AM — a
 * wrong entry rather than a missing one. A start that already carries its own
 * meridiem is left alone.
 */
function normalizeTimeRanges_(text) {
  if (!text) return text;
  // The start must look like a time: either it carries minutes, or "at"/"from"
  // introduces it. A bare number would otherwise swallow a day of the month —
  // "September 11 - 1:00 PM" read 11 as the start of a range and returned
  // eleven at night.
  var end = '\\s*(?:[-–—]|\\bto\\b)\\s*\\d{1,2}(?::\\d{2})?\\s*([ap]\\.?m\\.?)';
  text = text
    .replace(new RegExp('(\\d{1,2}:\\d{2})(?!\\s*[ap]\\.?m)' + end, 'gi'), '$1 $2')
    .replace(new RegExp('\\b(at|from)\\s+(\\d{1,2}(?::\\d{2})?)(?!\\s*[ap]\\.?m)' + end, 'gi'),
             '$1 $2 $3');
  // A bare start with neither minutes nor an introducer — "3-4 pm" — is a
  // range too, unless the number follows a month name and so is the day.
  var monthBefore = new RegExp('\\b(?:' + MONTH_PAT_ + ')\\.?\\s+$', 'i');
  return text.replace(new RegExp('\\b(\\d{1,2})' + end, 'gi'),
    function (whole, start, meridiem, offset, all) {
      return monthBefore.test(all.slice(0, offset)) ? whole : start + ' ' + meridiem;
    });
}


/**
 * Find a time of day anywhere in the text.
 *
 * Used when a date and a time are both present but not adjacent, which is how
 * announcements usually write them. Returns {hour, minute, tzName} or null.
 */
function findTimeInText_(text) {
  if (!text) return null;
  var tzOf = function (abbr) {
    return abbr ? (TZ_ABBREV_[abbr.toUpperCase()] || null) : null;
  };
  var m;

  // H[:MM] am/pm — the least ambiguous form, so it wins.
  m = text.match(new RegExp('\\b(\\d{1,2})(?::(\\d{2}))?\\s*(a\\.?m\\.?|p\\.?m\\.?)' + TZ_PAT_, 'i'));
  if (m) {
    var h = parseInt(m[1]) % 12;
    if (/^p/i.test(m[3])) h += 12;
    return { hour: h, minute: m[2] ? parseInt(m[2]) : 0, tzName: tzOf(m[4]) };
  }

  m = text.match(new RegExp('\\b(noon|midday|midnight)\\b' + TZ_PAT_, 'i'));
  if (m) {
    return { hour: /midnight/i.test(m[1]) ? 0 : 12, minute: 0, tzName: tzOf(m[2]) };
  }

  m = text.match(new RegExp('\\b([01]?\\d|2[0-3]):([0-5]\\d)\\b' + TZ_PAT_, 'i'));
  if (m) {
    return { hour: parseInt(m[1]), minute: parseInt(m[2]), tzName: tzOf(m[3]) };
  }

  // Bare four digits are a time only when introduced by "at" or carrying a
  // timezone; otherwise meeting IDs, years and phone numbers would read as one.
  m = text.match(new RegExp('\\bat\\s+([01]\\d|2[0-3])([0-5]\\d)\\b' + TZ_PAT_, 'i'));
  if (m) return { hour: parseInt(m[1]), minute: parseInt(m[2]), tzName: tzOf(m[3]) };
  m = text.match(new RegExp('\\b([01]\\d|2[0-3])([0-5]\\d)\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?', 'i'));
  if (m) return { hour: parseInt(m[1]), minute: parseInt(m[2]), tzName: tzOf(m[3]) };

  return null;
}


/**
 * Assemble the parse result for a wall-clock time in a named timezone.
 */
function buildDateTimeResult_(year, month, day, hour, minute, tzName) {
  var timestamp = dateInTimezone_(year, month, day, hour, minute, tzName);
  var displayD = new Date(timestamp * 1000);
  return {
    timestamp: timestamp,
    displayDate: Utilities.formatDate(displayD, DEFAULT_TIMEZONE, 'EEE MMM d, yyyy'),
    displayTime: Utilities.formatDate(displayD, DEFAULT_TIMEZONE, 'HH:mm'),
    tzInfo: Utilities.formatDate(displayD, DEFAULT_TIMEZONE, 'z')
  };
}


var DAY_NAMES_ = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday',
                  'friday', 'saturday'];


/**
 * Resolve a date written relative to when the message was sent.
 *
 * "this coming Friday" and "tomorrow" are clear to a reader holding the mail
 * and meaningless without it, so this is the one parse that needs the
 * message's own date. Anchored in the app timezone, so tomorrow is the
 * reader's tomorrow.
 *
 * A day name resolves to its next occurrence after the message date, never the
 * same day, and "next Friday" is read the same as "this Friday" — the sooner
 * reading is the one usually meant, and a date that is too early is easier to
 * notice than one a week late. Returns {year, month, day} or null.
 */
function resolveRelativeDate_(text, msgDate) {
  if (!text || !msgDate) return null;

  var stamp = Utilities.formatDate(msgDate, DEFAULT_TIMEZONE, 'yyyy-MM-dd').split('-');
  var base = new Date(Date.UTC(parseInt(stamp[0]), parseInt(stamp[1]) - 1, parseInt(stamp[2])));
  var out = function (d) {
    return { year: d.getUTCFullYear(), month: d.getUTCMonth(), day: d.getUTCDate() };
  };

  if (/\btoday\b|\btonight\b/i.test(text)) return out(base);
  if (/\btomorrow\b/i.test(text)) {
    base.setUTCDate(base.getUTCDate() + 1);
    return out(base);
  }

  // A bare day of the month, as in "Friday the 11th": more specific than the
  // day name beside it, so it is tried first.
  var dayNum = text.match(/\bthe\s+(\d{1,2})(?:st|nd|rd|th)\b/i);
  if (dayNum) {
    var d = parseInt(dayNum[1]);
    if (d >= 1 && d <= 31) {
      var y = base.getUTCFullYear(), m = base.getUTCMonth();
      if (d < base.getUTCDate()) {
        m += 1;
        if (m > 11) { m = 0; y += 1; }
      }
      return { year: y, month: m, day: d };
    }
  }

  var named = text.match(new RegExp(
    '\\b(?:this\\s+|next\\s+|coming\\s+|this\\s+coming\\s+)?(' + DAY_NAMES_.join('|') + ')\\b', 'i'));
  if (named) {
    var want = DAY_NAMES_.indexOf(named[1].toLowerCase());
    var delta = (want - base.getUTCDay() + 7) % 7;
    if (delta === 0) delta = 7;
    base.setUTCDate(base.getUTCDate() + delta);
    return out(base);
  }

  return null;
}


/**
 * Year for a month/day written without one.
 *
 * The message's year is right almost always; the exception is a date that
 * falls well before the message — a December mail about a January meeting —
 * which is next year's. Two months back is the line: closer than that and it
 * is last week's minutes, not a meeting a year in the past.
 */
function yearFor_(month, day, fallbackYear, anchor) {
  if (!anchor) return fallbackYear;
  var a = Utilities.formatDate(anchor, DEFAULT_TIMEZONE, 'yyyy-MM-dd').split('-');
  var ay = parseInt(a[0]);
  var daysBehind = (Date.UTC(ay, parseInt(a[1]) - 1, parseInt(a[2])) - Date.UTC(ay, month, day)) / 86400000;
  return daysBehind > 60 ? ay + 1 : ay;
}


/**
 * Find a date and a time independently and combine them.
 *
 * The combined patterns require the two to sit adjacent in one expression.
 * Announcements commonly label them on separate lines, a sentence may give the
 * time first, and a separator the patterns do not anticipate breaks the match
 * even when both parts are plainly present. This is also where a combined
 * pattern lands when it matched something that turned out not to be a date —
 * an ISO date read as a numeric one, say — so a misread never costs the parse.
 */
function decoupledDateTime_(text, fallbackYear, defaultTz, anchor) {
  var loneTime = findTimeInText_(text);
  if (!loneTime) return null;

  // The sentence carrying the time is where its date is, if it has one: a
  // deadline named earlier in the mail must not lend its date to the meeting.
  var loneDate = null;
  var segments = text.split(/(?<=[.!?])\s+|\n+/);
  for (var i = 0; i < segments.length; i++) {
    var segTime = findTimeInText_(segments[i]);
    if (!segTime) continue;
    loneTime = segTime;
    loneDate = parseDateOnly_(segments[i], fallbackYear, anchor);
    if (!loneDate && anchor) {
      var rel = resolveRelativeDate_(segments[i], anchor);
      if (rel) loneDate = buildDateOnlyResult_(rel.year, rel.month, rel.day);
    }
    break;
  }
  if (!loneDate) loneDate = parseDateOnly_(text, fallbackYear, anchor);
  if (!loneDate) return null;

  var ld = Utilities.formatDate(new Date(loneDate.timestamp * 1000),
                                DEFAULT_TIMEZONE, 'yyyy-MM-dd').split('-');
  return buildDateTimeResult_(parseInt(ld[0]), parseInt(ld[1]) - 1, parseInt(ld[2]),
                              loneTime.hour, loneTime.minute,
                              loneTime.tzName || defaultTz);
}


/**
 * Parse a date+time from a text string.
 * Handles: [Dayname, ]Month DD[, YYYY][,] [at ]H[:MM] a.m./p.m. [(TZ)]
 * Returns {timestamp, displayDate, displayTime, tzInfo} or null.
 */
function parseDateTimeText_(text, fallbackYear, defaultTz, anchor) {
  if (!text) return null;
  defaultTz = defaultTz || DEFAULT_TIMEZONE;
  text = normalizeTimeRanges_(text);

  var regex = new RegExp(
    '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
    '(' + MONTH_PAT_ + ')\\.?' +                              // (1) month
    '\\s+(\\d{1,2})(?:st|nd|rd|th)?' +                       // (2) day + optional ordinal
    '(?:,?\\s*(\\d{4}))?' +                                // (3) optional year
    ',?\\s+(?:(?:at|from)\\s+)?' +                           // separator
    '(\\d{1,2})(?::(\\d{2}))?\\s*' +                       // (4) hour (5) min
    '(a\\.?m\\.?|p\\.?m\\.?|AM|PM)' +                     // (6) am/pm
    '(?:\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?)?',  // (7) tz
    'i'
  );

  var match = text.match(regex);

  // European date order fallback: [Dayname] DD[ordinal] Month [YYYY] ... H[:MM] am/pm [(TZ)]
  if (!match) {
    var euRegex = new RegExp(
      '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
      '(\\d{1,2})(?:st|nd|rd|th)?\\s+' +                      // (1) day + optional ordinal
      '(' + MONTH_PAT_ + ')\\.?' +                                 // (2) month
      '(?:,?\\s*(\\d{4}))?' +                                  // (3) optional year
      '(?:[,\\s\\-]+|\\s+(?:(?:at|from)\\s+))' +                // separator (comma, dash, or "at")
      '(\\d{1,2})(?::(\\d{2}))?\\s*' +                         // (4) hour (5) min
      '(a\\.?m\\.?|p\\.?m\\.?|AM|PM)' +                       // (6) am/pm
      '(?:\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?)?',  // (7) tz
      'i'
    );
    match = text.match(euRegex);
    if (match) {
      // Swap day/month groups to normalize to same layout as US regex
      var dayStr = match[1];
      match[1] = match[2];  // month
      match[2] = dayStr;    // day
    }
  }

  // 24-hour time: EU date order: [Dayname] DD Month [YYYY] [at ]HH:MM [(TZ)]
  var is24h = false;
  if (!match) {
    var eu24Regex = new RegExp(
      '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
      '(\\d{1,2})(?:st|nd|rd|th)?\\s+' +                      // (1) day
      '(' + MONTH_PAT_ + ')\\.?' +                                 // (2) month
      '(?:,?\\s*(\\d{4}))?' +                                  // (3) optional year
      '(?:[,\\s\\-]+|\\s+(?:(?:at|from)\\s+))' +                // separator
      '(\\d{1,2}):(\\d{2})' +                                  // (4) hour (5) min — colon required
      '(?:\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?)?',  // (6) tz
      'i'
    );
    match = text.match(eu24Regex);
    if (match) {
      var dayStr24 = match[1];
      match[1] = match[2];  // month
      match[2] = dayStr24;  // day
      is24h = true;
    }
  }

  // 24-hour time: US date order: [Dayname, ]Month DD[, YYYY] [at ]HH:MM [(TZ)]
  if (!match) {
    var us24Regex = new RegExp(
      '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
      '(' + MONTH_PAT_ + ')\\.?' +                                 // (1) month
      '\\s+(\\d{1,2})(?:st|nd|rd|th)?' +                       // (2) day
      '(?:,?\\s*(\\d{4}))?' +                                  // (3) optional year
      ',?\\s+(?:(?:at|from)\\s+)?' +                             // separator
      '(\\d{1,2}):(\\d{2})' +                                  // (4) hour (5) min — colon required
      '(?:\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?)?',  // (6) tz
      'i'
    );
    match = text.match(us24Regex);
    if (match) is24h = true;
  }

  // Numeric date: [Dayname] [(]MM.DD[.YYYY][)] [at ]H[:MM] AM/PM [(TZ)]
  // Handles "Monday (03.02) at 11 AM ET", "03/02 at 2:30 PM", "3-2-2026 at 10am"
  var isNumeric = false;
  if (!match) {
    var numRegex = new RegExp(
      '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
      '\\(?' +                                                   // optional opening paren
      '(\\d{1,2})[./\\-](\\d{1,2})' +                           // (1) MM (2) DD
      '(?:[./\\-](\\d{2,4}))?' +                                // (3) optional year
      '\\)?' +                                                   // optional closing paren
      '(?:[,\\s]+|\\s+)(?:(?:at|from)\\s+)?' +                    // separator
      '(\\d{1,2})(?::(\\d{2}))?\\s*' +                           // (4) hour (5) min
      '(a\\.?m\\.?|p\\.?m\\.?|AM|PM)' +                         // (6) am/pm
      '(?:\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?)?',  // (7) tz
      'i'
    );
    match = text.match(numRegex);
    if (match) isNumeric = true;
  }

  // Numeric date with 24-hour time: [Dayname] [(]MM.DD[.YYYY][)] [at ]HH:MM [(TZ)]
  if (!match) {
    var num24Regex = new RegExp(
      '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
      '\\(?' +                                                   // optional opening paren
      '(\\d{1,2})[./\\-](\\d{1,2})' +                           // (1) MM (2) DD
      '(?:[./\\-](\\d{2,4}))?' +                                // (3) optional year
      '\\)?' +                                                   // optional closing paren
      '(?:[,\\s]+|\\s+)(?:(?:at|from)\\s+)?' +                    // separator
      '(\\d{1,2}):(\\d{2})' +                                   // (4) hour (5) min — colon required
      '(?:\\s*\\(?(E[SD]T|C[SD]T|M[SD]T|P[SD]T|ET|CT|MT|PT|UTC|GMT|CES?T)\\)?)?',  // (6) tz
      'i'
    );
    match = text.match(num24Regex);
    if (match) { isNumeric = true; is24h = true; }
  }

  if (!match) return decoupledDateTime_(text, fallbackYear, defaultTz, anchor);

  // Check for IANA timezone path near the matched time (e.g., "Europe/Zurich", "America/New_York")
  var ianaMatch = text.match(/\b(Africa|America|Antarctica|Asia|Atlantic|Australia|Europe|Indian|Pacific)\/[A-Za-z_]+(?:\/[A-Za-z_]+)?\b/);
  var ianaTz = ianaMatch ? ianaMatch[0] : null;

  // Numeric date: month and day are already numeric, no month-name lookup needed
  if (isNumeric) {
    var numMonth = parseInt(match[1]) - 1;  // 0-indexed
    var numDay = parseInt(match[2]);
    var numYear = match[3] ? parseInt(match[3]) : yearFor_(numMonth, numDay, fallbackYear, anchor);
    if (numYear < 100) numYear += 2000;  // handle 2-digit year
    if (numMonth < 0 || numMonth > 11 || numDay < 1 || numDay > 31) {
      return decoupledDateTime_(text, fallbackYear, defaultTz, anchor);
    }

    var numHour = parseInt(match[4]);
    var numMinute = parseInt(match[5] || '0');

    if (!is24h) {
      var numAmpm = match[6].replace(/\./g, '').toLowerCase();
      if (numAmpm === 'pm' && numHour < 12) numHour += 12;
      if (numAmpm === 'am' && numHour === 12) numHour = 0;
    }

    var numTzGroup = is24h ? match[6] : match[7];
    var numTzName = defaultTz;
    if (numTzGroup && TZ_ABBREV_[numTzGroup.toUpperCase()]) {
      numTzName = TZ_ABBREV_[numTzGroup.toUpperCase()];
    } else if (ianaTz) {
      numTzName = ianaTz;
    }

    var numTimestamp = dateInTimezone_(numYear, numMonth, numDay, numHour, numMinute, numTzName);
    var numDisplayD = new Date(numTimestamp * 1000);
    return {
      timestamp: numTimestamp,
      displayDate: Utilities.formatDate(numDisplayD, DEFAULT_TIMEZONE, 'EEE MMM d, yyyy'),
      displayTime: Utilities.formatDate(numDisplayD, DEFAULT_TIMEZONE, 'HH:mm'),
      tzInfo: Utilities.formatDate(numDisplayD, DEFAULT_TIMEZONE, 'z')
    };
  }

  var month = monthIndex_(match[1]);
  if (month === undefined) return decoupledDateTime_(text, fallbackYear, defaultTz, anchor);

  var day = parseInt(match[2]);
  var year = match[3] ? parseInt(match[3]) : yearFor_(month, day, fallbackYear, anchor);
  var hour = parseInt(match[4]);
  var minute = parseInt(match[5] || '0');

  if (!is24h) {
    var ampm = match[6].replace(/\./g, '').toLowerCase();
    if (ampm === 'pm' && hour < 12) hour += 12;
    if (ampm === 'am' && hour === 12) hour = 0;
  }

  // Resolve timezone: explicit in text > IANA path > sender-based default
  var tzGroup = is24h ? match[6] : match[7];
  var tzName = defaultTz;
  if (tzGroup && TZ_ABBREV_[tzGroup.toUpperCase()]) {
    tzName = TZ_ABBREV_[tzGroup.toUpperCase()];
  } else if (ianaTz) {
    tzName = ianaTz;
  }

  return buildDateTimeResult_(year, month, day, hour, minute, tzName);
}


// ============================================================
// All-day event extraction (date without time)
// ============================================================

/**
 * Extract a date (no time) from subject, then body.
 * Returns {timestamp (noon), displayDate} or null.
 */
function extractDateOnly_(subject, body, fallbackYear, msgDate) {
  body = stripMailHeaders_(body);
  var result = parseDateOnly_(subject, fallbackYear, msgDate);
  if (result) return result;

  if (body) {
    var lines = body.split(/\n/);
    // Prefer lines with "Date" label
    for (var i = 0; i < lines.length; i++) {
      if (/^\s*Date/i.test(lines[i])) {
        result = parseDateOnly_(lines[i], fallbackYear, msgDate);
        if (result) return result;
      }
    }
    result = parseDateOnly_(body, fallbackYear, msgDate);
  }
  if (!result && msgDate) {
    var rel2 = resolveRelativeDate_(subject, msgDate) || resolveRelativeDate_(body, msgDate);
    if (rel2) result = buildDateOnlyResult_(rel2.year, rel2.month, rel2.day);
  }

  return result;
}


/**
 * Parse a date (no time required) from text.
 * Handles: Month DD[, YYYY] / DD Month [YYYY]
 * Returns {timestamp (noon Eastern), displayDate} or null.
 */
function parseDateOnly_(text, fallbackYear, anchor) {
  if (!text) return null;

  var month, day, year;

  // US order: [Dayname, ]Month DD[, YYYY]
  var usRegex = new RegExp(
    '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
    '(' + MONTH_PAT_ + ')\\.?' +
    '\\s+(\\d{1,2})(?:st|nd|rd|th)?' +
    '(?:,?\\s*(\\d{4}))?',
    'i'
  );
  var match = text.match(usRegex);
  if (match) {
    month = monthIndex_(match[1]);
    if (month !== undefined) {
      day = parseInt(match[2]);
      year = match[3] ? parseInt(match[3]) : yearFor_(month, day, fallbackYear, anchor);
      return buildDateOnlyResult_(year, month, day);
    }
  }

  // EU order: [Dayname, ]DD Month [YYYY]
  var euRegex = new RegExp(
    '(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\s*)?' +
    '(\\d{1,2})(?:st|nd|rd|th)?\\s+' +
    '(' + MONTH_PAT_ + ')\\.?' +
    '(?:,?\\s*(\\d{4}))?',
    'i'
  );
  match = text.match(euRegex);
  if (match) {
    month = monthIndex_(match[2]);
    if (month !== undefined) {
      day = parseInt(match[1]);
      year = match[3] ? parseInt(match[3]) : yearFor_(month, day, fallbackYear, anchor);
      return buildDateOnlyResult_(year, month, day);
    }
  }

  // ISO, as automated mail writes it.
  match = text.match(/\b(\d{4})-(\d{2})-(\d{2})\b/);
  if (match) {
    return buildDateOnlyResult_(parseInt(match[1]), parseInt(match[2]) - 1, parseInt(match[3]));
  }

  // Numeric M/D[/YY[YY]], read US-order to match the combined patterns.
  match = text.match(/\b(\d{1,2})\/(\d{1,2})(?:\/(\d{2,4}))?\b/);
  if (match) {
    year = match[3] ? parseInt(match[3]) : yearFor_(month, day, fallbackYear, anchor);
    if (year < 100) year += 2000;
    return buildDateOnlyResult_(year, parseInt(match[1]) - 1, parseInt(match[2]));
  }

  return null;
}


/**
 * Build an all-day date result with timestamp at noon Eastern.
 */
function buildDateOnlyResult_(year, month, day) {
  var timestamp = dateInTimezone_(year, month, day, 12, 0, DEFAULT_TIMEZONE);
  var displayD = new Date(timestamp * 1000);
  return {
    timestamp: timestamp,
    displayDate: Utilities.formatDate(displayD, DEFAULT_TIMEZONE, 'EEE MMM d, yyyy')
  };
}


// ============================================================
// Main trigger and card building
// ============================================================

function buildDiagCard_(info) {
  var section = CardService.newCardSection();
  for (var i = 0; i < info.length; i++) {
    section.addWidget(CardService.newDecoratedText().setText(info[i]));
  }
  return CardService.newCardBuilder()
    .setHeader(CardService.newCardHeader().setTitle('tjai diag'))
    .addSection(section)
    .build();
}


/**
 * Contextual trigger: called when user opens an email.
 */
function onGmailMessage(e) {
  var diag = [];
  try {
    var messageId = e.gmail.messageId;
    var message = GmailApp.getMessageById(messageId);
    var thread = message.getThread();
    var mail = currentMailParts_(messageId);
    var plainBody = message.getPlainBody();

    // Inspect calendar parts in the open message, without downloading images
    // or reading raw MIME (which includes every attachment's encoded bytes).
    var icsTexts = [];
    for (var m = 0; m < mail.parts.length; m++) {
      var part = mail.parts[m];
      if (part.mimeType === 'text/calendar' || /\.ics$/i.test(part.filename || '')) {
        icsTexts.push(mailPartText_(messageId, part));
      }
    }

    diag.push('ICS texts: ' + icsTexts.length);

    var gmailUrl = thread.getPermalink();

    // Try to extract event info for journal prefill
    var prefill = null;  // {content, date, time}

    // --- ICS path ---
    if (icsTexts.length > 0) {
      for (var i = 0; i < icsTexts.length; i++) {
        var events = parseICS_(icsTexts[i]);
        if (events.length > 0) {
          prefill = eventToPrefill_(events[0]);
          diag.push('Prefill from ICS: ' + prefill.content);
          break;
        }
      }
    }

    // --- Body-parse fallback ---
    if (!prefill) {
      diag.push('Trying body parse');
      var tryMsgs = [message];

      for (var t = 0; t < tryMsgs.length; t++) {
        var tryMsg = tryMsgs[t];
        var subject = tryMsg.getSubject();
        var body = plainBody;
        var msgYear = tryMsg.getDate().getFullYear();
        var senderTz = senderTimezone_(tryMsg.getFrom());
        var bodyNoSig = stripSignature_(body);

        var title = extractMeetingTitle_(subject, bodyNoSig);
        if (!title) { diag.push('msg[' + t + ']: no title'); continue; }

        var dt = extractDateTime_(subject, bodyNoSig, msgYear, senderTz, tryMsg.getDate());
        if (dt) {
          var zoomUrl = extractZoomUrl_(bodyNoSig) || extractZoomUrl_(subject);
          var indicoUrl = extractIndicoUrl_(bodyNoSig) || extractIndicoUrl_(subject);
          prefill = eventToPrefill_({
            summary: title, timestamp: dt.timestamp,
            displayTime: dt.displayTime, zoomUrl: zoomUrl, indicoUrl: indicoUrl
          });
          diag.push('Prefill from body: ' + prefill.content);
          break;
        }

        // All-day fallback: date only + Indico
        var indicoUrl2 = extractIndicoUrl_(bodyNoSig) || extractIndicoUrl_(subject);
        if (indicoUrl2) {
          var dateOnly = extractDateOnly_(subject, bodyNoSig, msgYear, tryMsg.getDate());
          if (dateOnly) {
            prefill = eventToPrefill_({
              summary: title, timestamp: dateOnly.timestamp,
              displayTime: 'All day', indicoUrl: indicoUrl2
            });
            diag.push('Prefill from allday: ' + prefill.content);
            break;
          }
        }
      }
    }

    // Even if full event detection failed, best-effort: grab dates, zoom/indico URLs
    if (!prefill) {
      var scanBody = stripSignature_(plainBody);
      var scanSubj = message.getSubject() || '';
      var scanYear = message.getDate().getFullYear();
      var foundZoom = extractZoomUrl_(scanBody) || extractZoomUrl_(scanSubj);
      var foundIndico = extractIndicoUrl_(scanBody) || extractIndicoUrl_(scanSubj);
      var foundDate = extractDateOnly_(scanSubj, scanBody, scanYear, message.getDate());
      var today = Utilities.formatDate(new Date(), DEFAULT_TIMEZONE, 'yyyyMMdd');

      if (foundZoom || foundIndico || foundDate) {
        var parts = [];
        var fallbackTitle = extractMeetingTitle_(scanSubj, scanBody) ||
            scanSubj.replace(/\[\[[^\]]*\]\]\s*/g, '')
                    .replace(/^(?:Re|Fwd|Fw)\s*:\s*/gi, '').trim();
        if (fallbackTitle) parts.push(fallbackTitle);
        if (foundZoom) parts.push('[zoom](' + foundZoom + ')');
        if (foundIndico) parts.push('[indico](' + foundIndico + ')');
        var prefillDate = today;
        if (foundDate) {
          var d = new Date(foundDate.timestamp * 1000);
          prefillDate = Utilities.formatDate(d, DEFAULT_TIMEZONE, 'yyyyMMdd');
        }
        prefill = { content: parts.join(' '), date: prefillDate, time: '' };
      }
    }

    // Build the single card with all sections
    var subj = message.getSubject() || '';
    var cleanTitle = subj.replace(/\[\[[^\]]*\]\]\s*/g, '').replace(/^(?:Re|Fwd|Fw)\s*:\s*/gi, '').trim();
    var capInfo = {
      messageId: messageId,
      subject: cleanTitle || subj,
      sender: message.getFrom() || '',
      count: currentImageParts_(mail).length
    };
    return [buildMainCard_(cleanTitle || subj, gmailUrl, prefill, capInfo)];
  } catch (err) {
    console.error('onGmailMessage: ' + err.message);
    diag.push('ERROR: ' + err.message);
    return [buildDiagCard_(diag)];
  }
}


/**
 * Convert a detected event object into journal prefill data.
 */
function eventToPrefill_(ev) {
  var parts = [ev.summary];
  if (ev.location && ev.location !== ev.zoomUrl) parts.push('@ ' + ev.location);
  if (ev.zoomUrl) parts.push('[zoom](' + ev.zoomUrl + ')');
  if (ev.indicoUrl) parts.push('[indico](' + ev.indicoUrl + ')');

  // Convert timestamp to YYYYMMDD and HHMM in local timezone
  var d = new Date(ev.timestamp * 1000);
  var date = Utilities.formatDate(d, DEFAULT_TIMEZONE, 'yyyyMMdd');
  var time = '';
  if (ev.displayTime && ev.displayTime !== 'All day') {
    time = Utilities.formatDate(d, DEFAULT_TIMEZONE, 'HHmm');
  }

  return { content: parts.join(' '), date: date, time: time };
}


/**
 * Parse ICS text and extract VEVENT fields.
 */
function parseICS_(icsText) {
  var events = [];
  // Unfold long lines (RFC 5545: continuation with leading space/tab)
  icsText = icsText.replace(/\r?\n[ \t]/g, '');

  var blocks = icsText.split('BEGIN:VEVENT');
  for (var i = 1; i < blocks.length; i++) {
    var block = blocks[i].split('END:VEVENT')[0];
    var ev = {};

    ev.summary = getICSField_(block, 'SUMMARY');
    ev.location = getICSField_(block, 'LOCATION');
    ev.description = getICSField_(block, 'DESCRIPTION');

    // Extract Zoom URL from both fields; prefer the longer (more complete) one
    var zoomLoc = extractZoomUrl_(ev.location);
    var zoomDesc = extractZoomUrl_(ev.description);
    if (zoomLoc && zoomDesc) {
      ev.zoomUrl = zoomDesc.length > zoomLoc.length ? zoomDesc : zoomLoc;
    } else {
      ev.zoomUrl = zoomLoc || zoomDesc;
    }

    // Extract Indico URL from description or location
    ev.indicoUrl = extractIndicoUrl_(ev.description) || extractIndicoUrl_(ev.location);

    var dtRaw = getICSFieldRaw_(block, 'DTSTART');
    if (dtRaw) {
      var parsed = parseICSDateTime_(dtRaw.params, dtRaw.value);
      ev.timestamp = parsed.timestamp;
      ev.displayDate = parsed.displayDate;
      ev.displayTime = parsed.displayTime;
    }

    if (ev.summary && ev.timestamp) {
      if (parsed.tzWarning) ev.tzWarning = parsed.tzWarning;
      if (parsed.tzInfo) ev.tzInfo = parsed.tzInfo;
      events.push(ev);
    }
  }
  return events;
}


/**
 * Extract a field value from an ICS block.
 * Handles FIELDNAME;params:value format.
 */
function getICSField_(block, fieldName) {
  var regex = new RegExp('^' + fieldName + '(?:;[^:]*)?:(.*)$', 'm');
  var match = block.match(regex);
  if (!match) return null;
  return match[1].replace(/\\n/g, '\n').replace(/\\,/g, ',').replace(/\\\\/g, '\\').trim();
}


/**
 * Extract field with params preserved (for DTSTART timezone handling).
 * Returns {params: "TZID=...", value: "20260215T143000"} or null.
 */
function getICSFieldRaw_(block, fieldName) {
  var regex = new RegExp('^' + fieldName + '(?:;([^:]*))?:(.*)$', 'm');
  var match = block.match(regex);
  if (!match) return null;
  return { params: match[1] || '', value: match[2].trim() };
}


/**
 * Resolve a TZID to an IANA timezone name.
 * Handles: IANA names (pass through), Windows names (map), unrecognized (throw).
 */
function resolveTimezone_(tzName) {
  // Check Windows timezone map first
  if (WINDOWS_TZ_[tzName]) {
    return WINDOWS_TZ_[tzName];
  }

  // Might be an IANA name already -- validate via probe.
  // Utilities.formatDate silently treats unrecognized names as UTC (no error thrown).
  // Detect by probing: format a known date in both UTC and the claimed timezone.
  // If results are identical and it's not actually UTC, the name is unrecognized.
  var probe = new Date(Date.UTC(2026, 6, 1, 12, 0, 0));  // July 1 noon UTC
  var probeUtc = Utilities.formatDate(probe, 'UTC', "yyyy-MM-dd'T'HH:mm:ss");
  var probeTz = Utilities.formatDate(probe, tzName, "yyyy-MM-dd'T'HH:mm:ss");
  if (probeUtc === probeTz && tzName !== 'UTC' && tzName !== 'GMT' &&
      tzName !== 'Etc/UTC' && tzName !== 'Etc/GMT') {
    throw new Error('Unrecognized timezone: ' + tzName);
  }

  return tzName;
}


/**
 * Parse ICS datetime with timezone handling.
 * Returns {timestamp, displayDate, displayTime, tzWarning?}.
 */
function parseICSDateTime_(params, value) {
  var result = { timestamp: null, displayDate: '', displayTime: 'All day' };

  value = value.replace(/\s+$/, '');
  if (value.length < 8) return result;

  var year = parseInt(value.substring(0, 4));
  var month = parseInt(value.substring(4, 6)) - 1;
  var day = parseInt(value.substring(6, 8));

  var hasTime = value.length >= 15 && value.charAt(8) === 'T';
  var hour = 12, minute = 0;

  if (hasTime) {
    hour = parseInt(value.substring(9, 11));
    minute = parseInt(value.substring(11, 13));
  }

  // Determine the timezone and create a Date
  var isUTC = value.endsWith('Z');

  if (isUTC) {
    // UTC time
    var d = new Date(Date.UTC(year, month, day, hour, minute, 0));
    result.timestamp = d.getTime() / 1000;
  } else if (params && params.indexOf('TZID=') !== -1) {
    // Explicit timezone
    var tzMatch = params.match(/TZID=([^;:]+)/);
    var rawTzName = tzMatch ? tzMatch[1].replace(/^"(.*)"$/, '$1') : DEFAULT_TIMEZONE;
    try {
      var resolvedTz = resolveTimezone_(rawTzName);
      result.timestamp = dateInTimezone_(year, month, day, hour, minute, resolvedTz);
    } catch (e) {
      result.tzWarning = 'Unknown timezone "' + rawTzName + '", using Eastern';
      result.timestamp = dateInTimezone_(year, month, day, hour, minute, DEFAULT_TIMEZONE);
    }
  } else {
    // No timezone specified -- assume Eastern
    result.timestamp = dateInTimezone_(year, month, day, hour, minute, DEFAULT_TIMEZONE);
  }

  // Display date/time in Eastern
  var displayD = new Date(result.timestamp * 1000);
  result.displayDate = Utilities.formatDate(displayD, DEFAULT_TIMEZONE, 'EEE MMM d, yyyy');
  result.tzInfo = Utilities.formatDate(displayD, DEFAULT_TIMEZONE, 'z');

  if (hasTime) {
    result.displayTime = Utilities.formatDate(displayD, DEFAULT_TIMEZONE, 'HH:mm');
  }

  return result;
}


/**
 * Convert a local datetime in a given IANA timezone to a Unix timestamp.
 * tzName must be a valid IANA name (use resolveTimezone_ first).
 */
function dateInTimezone_(year, month, day, hour, minute, tzName) {
  // Create a date at the given wall-clock time in UTC first.
  var utcDate = new Date(Date.UTC(year, month, day, hour, minute, 0));

  // Format in both UTC and target timezone to find the offset
  var utcFormatted = Utilities.formatDate(utcDate, 'UTC', "yyyy-MM-dd'T'HH:mm:ss");
  var tzFormatted = Utilities.formatDate(utcDate, tzName, "yyyy-MM-dd'T'HH:mm:ss");

  // Parse both back to get the offset in ms
  var utcMs = parseDateStr_(utcFormatted);
  var tzMs = parseDateStr_(tzFormatted);
  var offsetMs = tzMs - utcMs;

  // The actual UTC time = wall clock time - offset
  var actualUtcMs = utcDate.getTime() - offsetMs;
  return actualUtcMs / 1000;
}


/**
 * Parse "yyyy-MM-ddTHH:mm:ss" to milliseconds (treating as UTC).
 */
function parseDateStr_(str) {
  var parts = str.split('T');
  var dateParts = parts[0].split('-');
  var timeParts = parts[1].split(':');
  return Date.UTC(
    parseInt(dateParts[0]), parseInt(dateParts[1]) - 1, parseInt(dateParts[2]),
    parseInt(timeParts[0]), parseInt(timeParts[1]), parseInt(timeParts[2])
  );
}


function pad_(n) {
  return n < 10 ? '0' + n : '' + n;
}


/**
 * Build a Card for one event, with memory section at bottom.
 */
/**
 * Build the main card with all four sections: journal, bookmark, memory, images.
 * journalPrefill is optional {content, date, time} from auto-detected events;
 * capInfo is {messageId, subject, sender, count} for the images section.
 */
function buildMainCard_(emailTitle, gmailUrl, journalPrefill, capInfo) {
  var header = CardService.newCardHeader()
    .setTitle('tjai');

  return CardService.newCardBuilder()
    .setHeader(header)
    .addSection(buildJournalSection_(gmailUrl, journalPrefill, emailTitle))
    .addSection(buildBookmarkSection_(emailTitle, gmailUrl))
    .addSection(buildMemorySection_(gmailUrl, emailTitle))
    .addSection(buildCapturesSection_(capInfo, gmailUrl))
    .build();
}


/**
 * Journal entry section — prefilled from auto-detection or empty with today's date.
 */
function buildJournalSection_(gmailUrl, prefill, emailTitle) {
  var section = CardService.newCardSection()
    .setHeader('JOURNAL ENTRY');

  var contentDefault = (prefill && prefill.content) ? prefill.content : (emailTitle || '');
  section.addWidget(
    CardService.newTextInput()
      .setFieldName('jrn_content')
      .setTitle('Content')
      .setValue(contentDefault)
      .setMultiline(true)
  );

  var today = Utilities.formatDate(new Date(), DEFAULT_TIMEZONE, 'yyyyMMdd');
  section.addWidget(
    CardService.newTextInput()
      .setFieldName('jrn_date')
      .setTitle('Date')
      .setHint('YYYYMMDD')
      .setValue(prefill ? prefill.date : today)
  );

  section.addWidget(
    CardService.newTextInput()
      .setFieldName('jrn_time')
      .setTitle('Time (optional)')
      .setHint('HHMM (e.g. 1430)')
      .setValue(prefill ? prefill.time : '')
  );

  section.addWidget(
    CardService.newTextInput()
      .setFieldName('jrn_tags')
      .setTitle('Tags, context')
      .setHint(':tag =context')
  );

  var action = CardService.newAction()
    .setFunctionName('addJournal')
    .setParameters({ gmail_url: gmailUrl || '' });

  section.addWidget(
    CardService.newTextButton()
      .setText('Add journal entry')
      .setOnClickAction(action)
  );

  return section;
}


/**
 * Bookmark section — title prefilled from email subject.
 */
function buildBookmarkSection_(title, gmailUrl) {
  var section = CardService.newCardSection()
    .setHeader('BOOKMARK');

  section.addWidget(
    CardService.newTextInput()
      .setFieldName('bm_title')
      .setTitle('Title')
      .setValue(title)
  );

  section.addWidget(
    CardService.newTextInput()
      .setFieldName('bm_tags')
      .setTitle('Tags, context')
      .setHint(':tag =context')
  );

  var action = CardService.newAction()
    .setFunctionName('addBookmark')
    .setParameters({ gmail_url: gmailUrl || '' });

  section.addWidget(
    CardService.newTextButton()
      .setText('Save bookmark')
      .setOnClickAction(action)
  );

  return section;
}


/**
 * Memory section — free-form note.
 */
function buildMemorySection_(gmailUrl, emailSubject) {
  var section = CardService.newCardSection()
    .setHeader('MEMORY');

  section.addWidget(
    CardService.newTextInput()
      .setFieldName('mem_content')
      .setTitle('Content')
      .setValue(emailSubject || '')
      .setHint('note text :tag =context')
      .setMultiline(true)
  );

  var action = CardService.newAction()
    .setFunctionName('addMemory')
    .setParameters({ gmail_url: gmailUrl || '' });

  section.addWidget(
    CardService.newTextButton()
      .setText('Add memory')
      .setOnClickAction(action)
  );

  return section;
}


/**
 * Images section — stash the message's image attachments in tjai as a
 * capture (docs/addons.md). Inline pasted screenshots count; images under
 * CAPTURE_MIN_BYTES (tracking pixels, icons) do not.
 */
function buildCapturesSection_(capInfo, gmailUrl) {
  var section = CardService.newCardSection()
    .setHeader('IMAGES');
  var n = capInfo ? capInfo.count : 0;
  section.addWidget(
    CardService.newDecoratedText()
      .setText(n === 0
        ? 'No images in this mail'
        : (n + (n === 1 ? ' image' : ' images') + ' in this mail'))
  );
  if (n === 0) return section;

  section.addWidget(
    CardService.newTextInput()
      .setFieldName('cap_note')
      .setTitle('Note')
      .setHint('note :tag =context')
      .setMultiline(true)
  );

  var params = {
    message_id: capInfo.messageId,
    subject: capInfo.subject || '',
    sender: capInfo.sender || '',
    gmail_url: gmailUrl || ''
  };
  section.addWidget(
    CardService.newTextButton()
      .setText('Stash images')
      .setOnClickAction(CardService.newAction().setFunctionName('stashCaptures').setParameters(params))
  );

  return section;
}


/** Read one message's MIME structure; attachment bodies remain on Gmail. */
function currentMailParts_(messageId) {
  var result = Gmail.Users.Messages.get('me', messageId, { format: 'full', fields: 'id,payload' });
  if (!result || !result.payload) throw new Error('Gmail returned no message content');
  var parts = [];
  function visit(part) {
    if (part.mimeType === 'message/rfc822') return; // attached mail is a separate message
    if (part.parts && part.parts.length) part.parts.forEach(visit);
    else parts.push(part);
  }
  visit(result.payload);
  var html = parts.filter(function(p) { return p.mimeType === 'text/html' && !p.filename; })
    .map(function(p) { return mailPartText_(messageId, p); }).join('\n');
  return { parts: parts, html: html };
}


function mailPartBytes_(messageId, part) {
  var body = part.body || {};
  if (body.attachmentId) {
    body = Gmail.Users.Messages.Attachments.get('me', messageId, body.attachmentId);
  }
  // Apps Script's advanced Gmail service returns body data as a byte array;
  // the REST form is a base64url string. Both are accepted.
  if (body && Array.isArray(body.data)) return body.data;
  if (body && typeof body.data === 'string') return Utilities.base64DecodeWebSafe(body.data);
  // An empty part (size 0) carries no data field; it reads as empty, not as a failure.
  if (body && !body.size) return [];
  throw new Error('Gmail returned no data for ' + (part.filename || part.mimeType) +
                  ' (' + (body && body.size) + ' bytes)');
}


function mailPartText_(messageId, part) {
  return Utilities.newBlob(mailPartBytes_(messageId, part)).getDataAsString('UTF-8');
}


function partHeader_(part, name) {
  var headers = part.headers || [];
  for (var i = 0; i < headers.length; i++) {
    if (headers[i].name.toLowerCase() === name.toLowerCase()) return headers[i].value;
  }
  return '';
}


function htmlAttribute_(tag, name) {
  var match = tag.match(new RegExp('\\s' + name + '\\s*=\\s*(?:"([^"]*)"|\'([^\']*)\'|([^\\s>]+))', 'i'));
  return match ? (match[1] || match[2] || match[3] || '').replace(/&amp;/gi, '&') : '';
}


/** Image references outside reply quotations, without reading earlier mail. */
function mailImageReferences_(html) {
  var all = Object.create(null), current = Object.create(null), stack = [];
  var quoted = false, outlookQuote = false;
  // Respect quoted attribute values, which may themselves contain > characters.
  var tags = /<!--[\s\S]*?-->|<\/?([a-z][\w:-]*)\b(?:[^"'<>]|"[^"]*"|'[^']*')*>/gi;
  var match;
  while ((match = tags.exec(html))) {
    if (!match[1]) continue;
    var tag = match[0], name = match[1].toLowerCase();
    if (/^<\//.test(tag)) {
      for (var i = stack.length - 1; i >= 0; i--) {
        if (stack[i].name === name) {
          quoted = stack[i].quoted;
          stack.length = i;
          break;
        }
      }
      continue;
    }
    var classes = htmlAttribute_(tag, 'class');
    var id = htmlAttribute_(tag, 'id');
    if (/^divRplyFwdMsg$/i.test(id)) outlookQuote = true;
    var thisQuoted = quoted || outlookQuote || name === 'blockquote' ||
      /(?:^|\s)(?:gmail_quote|gmail_extra|yahoo_quoted|protonmail_quote)(?:\s|$)/i.test(classes);
    if (name === 'img') {
      var src = htmlAttribute_(tag, 'src');
      if (src) {
        all[src] = true;
        if (!thisQuoted) current[src] = true;
      }
    }
    if (!/^(?:area|base|br|col|embed|hr|img|input|link|meta|param|source|track|wbr)$/.test(name) && !/\/\s*>$/.test(tag)) {
      stack.push({ name: name, quoted: quoted });
      quoted = thisQuoted;
    }
  }
  return { all: all, current: current };
}


function currentImageParts_(mail) {
  var refs = mailImageReferences_(mail.html);
  return mail.parts.filter(function(part) {
    if ((part.mimeType || '').indexOf('image/') !== 0 || (part.body || {}).size < CAPTURE_MIN_BYTES) return false;
    var disposition = partHeader_(part, 'Content-Disposition');
    if (/^attachment\b/i.test(disposition)) return true;
    var cid = partHeader_(part, 'Content-ID').replace(/^<|>$/g, '');
    var ref = cid ? 'cid:' + cid : partHeader_(part, 'Content-Location');
    if (ref && refs.all[ref]) return !!refs.current[ref];
    // Unreferenced inline parts belong to quoted/hidden content. Ordinary
    // attached files, including images on a plain-text message, still count.
    return !/^inline\b/i.test(disposition);
  });
}


function captureImageBlob_(messageId, part, index) {
  var ext = (part.mimeType.split('/')[1] || 'png').replace('jpeg', 'jpg');
  return Utilities.newBlob(mailPartBytes_(messageId, part), part.mimeType,
                           part.filename || 'image-' + (index + 1) + '.' + ext);
}


/**
 * Action handler: post the message's images to tjai as a capture.
 */
function stashCaptures(e) {
  try {
    return stashCurrentCaptures_(e);
  } catch (err) {
    console.error('stashCaptures: ' + err.message);
    return notify_('Error: ' + err.message);
  }
}


function stashCurrentCaptures_(e) {
  var params = e.commonEventObject.parameters;
  var formInputs = e.commonEventObject.formInputs || {};
  var apiKey = getApiKey_();
  if (!apiKey) {
    return notify_('API key not set. Run setApiKey first.');
  }

  var message = GmailApp.getMessageById(params.message_id);
  var images = currentImageParts_(currentMailParts_(params.message_id));
  if (images.length === 0) {
    return notify_('No images in this mail');
  }

  var raw = (formInputs.cap_note && formInputs.cap_note.stringInputs.value[0]) || '';
  var parsed = parseTagsFromText_(raw);

  var payload = {
    subject: params.subject || message.getSubject() || '',
    sender: params.sender || message.getFrom() || '',
    gmail_url: params.gmail_url || '',
    note: parsed.content,
    tags: parsed.tags.join(','),
    context: parsed.context || '',
    source: 'gmail'
  };
  for (var i = 0; i < images.length; i++) {
    payload['img' + i] = captureImageBlob_(params.message_id, images[i], i);
  }

  // A payload object holding blobs goes out as multipart/form-data.
  var response = UrlFetchApp.fetch(TJAI_CAPTURE_URL, {
    method: 'post',
    headers: { 'Authorization': 'Bearer ' + apiKey },
    payload: payload,
    muteHttpExceptions: true
  });
  var code = response.getResponseCode();
  var body = null;
  var text;
  try {
    body = JSON.parse(response.getContentText());
    text = (code === 200 && body.status === 'ok')
      ? 'Stashed ' + body.files + (body.files === 1 ? ' image' : ' images')
      : 'Error: ' + (body.error || 'HTTP ' + code);
  } catch (err) {
    text = 'Error: HTTP ' + code + ' (non-JSON response)';
  }
  if (!(body && body.status === 'ok')) {
    return notify_(text);
  }
  // Success: a card with links to the new capture and to the Captures page.
  return CardService.newActionResponseBuilder()
    .setNotification(CardService.newNotification().setText(text))
    .setNavigation(CardService.newNavigation().pushCard(stashResultCard_(text, body.url)))
    .build();
}


function stashResultCard_(text, entryUrl) {
  var section = CardService.newCardSection();
  section.addWidget(CardService.newDecoratedText().setText(text));
  if (entryUrl) {
    section.addWidget(
      CardService.newTextButton()
        .setText('Open capture')
        .setOpenLink(CardService.newOpenLink().setUrl(entryUrl))
    );
  }
  section.addWidget(
    CardService.newTextButton()
      .setText('All captures')
      .setOpenLink(CardService.newOpenLink().setUrl(TJAI_CAPTURES_PAGE))
  );
  return CardService.newCardBuilder()
    .setHeader(CardService.newCardHeader().setTitle('tjai'))
    .addSection(section)
    .build();
}


function notify_(text) {
  return CardService.newActionResponseBuilder()
    .setNotification(CardService.newNotification().setText(text))
    .build();
}


/**
 * Parse memory/tag input: extract :tags and =context from text.
 * "some note :physics =epic" → {content: "some note", tags: ["physics"], context: "epic"}
 */
function parseTagsFromText_(text) {
  var context = null;
  var tags = [];

  // Extract =context (take last one if multiple)
  text = text.replace(/\s+=(\S+)/g, function(_, c) { context = c; return ''; });
  // Extract :tags
  text = text.replace(/\s+:(\S+)/g, function(_, t) { tags.push(t); return ''; });
  // Also handle at start of string
  text = text.replace(/^=(\S+)\s*/g, function(_, c) { context = c; return ''; });
  text = text.replace(/^:(\S+)\s*/g, function(_, t) { tags.push(t); return ''; });

  return { content: text.trim(), tags: tags, context: context };
}


/**
 * Action handler: save email as tjai bookmark.
 */
function addBookmark(e) {
  var params = e.commonEventObject.parameters;
  var formInputs = e.commonEventObject.formInputs || {};
  var apiKey = getApiKey_();
  if (!apiKey) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('API key not set. Run setApiKey first.'))
      .build();
  }

  var title = (formInputs.bm_title && formInputs.bm_title.stringInputs.value[0]) || '';
  var tagsRaw = (formInputs.bm_tags && formInputs.bm_tags.stringInputs.value[0]) || '';
  var gmailUrl = params.gmail_url || '';

  if (!title.trim()) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('Title is required'))
      .build();
  }

  // Parse =context from tags field
  var parsed = parseTagsFromText_(' ' + tagsRaw);  // leading space so regex matches
  var content = '[' + title.trim() + '](' + gmailUrl + ')';

  var payload = {
    kind: 'bookmark',
    content: content,
    tags: parsed.tags.join(','),
    context: parsed.context || '',
    source: 'gmail'
  };

  return postToTjai_(TJAI_ENTRY_URL, payload);
}


/**
 * Action handler: create a free-form journal entry.
 */
function addJournal(e) {
  var params = e.commonEventObject.parameters;
  var formInputs = e.commonEventObject.formInputs || {};
  var apiKey = getApiKey_();
  if (!apiKey) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('API key not set. Run setApiKey first.'))
      .build();
  }

  var content = (formInputs.jrn_content && formInputs.jrn_content.stringInputs.value[0]) || '';
  if (!content.trim()) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('Content is required'))
      .build();
  }

  var dateStr = (formInputs.jrn_date && formInputs.jrn_date.stringInputs.value[0]) || '';
  if (!dateStr.match(/^\d{8}$/)) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('Date must be YYYYMMDD'))
      .build();
  }

  var timeStr = (formInputs.jrn_time && formInputs.jrn_time.stringInputs.value[0]) || '';
  timeStr = timeStr.trim();
  if (timeStr && !timeStr.match(/^\d{4}$/)) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('Time must be HHMM (e.g. 1430)'))
      .build();
  }

  var tagsRaw = (formInputs.jrn_tags && formInputs.jrn_tags.stringInputs.value[0]) || '';
  var gmailUrl = params.gmail_url || '';

  // Append gmail link to content
  var fullContent = content.trim();
  if (gmailUrl) {
    fullContent += ' [gmail](' + gmailUrl + ')';
  }

  var parsed = parseTagsFromText_(' ' + tagsRaw);

  var payload = {
    kind: 'journal',
    content: fullContent,
    event_date: dateStr,
    event_time: timeStr,
    all_day: !timeStr,
    tags: parsed.tags.join(','),
    context: parsed.context || '',
    source: 'gmail'
  };

  return postToTjai_(TJAI_ENTRY_URL, payload);
}


/**
 * Action handler: add a memory note with gmail link.
 */
function addMemory(e) {
  var params = e.commonEventObject.parameters;
  var formInputs = e.commonEventObject.formInputs || {};
  var apiKey = getApiKey_();
  if (!apiKey) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('API key not set. Run setApiKey first.'))
      .build();
  }

  var raw = (formInputs.mem_content && formInputs.mem_content.stringInputs.value[0]) || '';
  if (!raw.trim()) {
    return CardService.newActionResponseBuilder()
      .setNotification(CardService.newNotification().setText('Enter some text first'))
      .build();
  }

  var parsed = parseTagsFromText_(raw);
  var gmailUrl = params.gmail_url || '';

  // Append gmail link to content
  var fullContent = parsed.content;
  if (gmailUrl) {
    fullContent += ' [gmail](' + gmailUrl + ')';
  }

  var payload = {
    kind: 'memory',
    content: fullContent,
    tags: parsed.tags.join(','),
    context: parsed.context || '',
    source: 'gmail'
  };

  return postToTjai_(TJAI_ENTRY_URL, payload);
}


/**
 * Shared helper: POST payload to a tjai API endpoint.
 */
function postToTjai_(url, payload) {
  var apiKey = getApiKey_();
  var options = {
    method: 'post',
    contentType: 'application/json',
    headers: { 'Authorization': 'Bearer ' + apiKey },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  var response = UrlFetchApp.fetch(url, options);
  var code = response.getResponseCode();
  var message;
  try {
    var body = JSON.parse(response.getContentText());
    if (code === 200 && body.status === 'ok') {
      message = 'Added: ' + body.content;
    } else {
      message = 'Error: ' + (body.error || 'HTTP ' + code);
    }
  } catch (err) {
    message = 'Error: HTTP ' + code + ' (non-JSON response)';
  }

  return CardService.newActionResponseBuilder()
    .setNotification(CardService.newNotification().setText(message))
    .build();
}


/**
 * Utility: set API key in user properties. Already done, key is stored.
 * Only needed again if user properties are cleared.
 * Key source: tjai SysConfig DB (key='gmail_addon_api_key')
 * or ~/.env TJAI_GMAIL_ADDON_API_KEY.
 */
function setApiKey(key) {
  if (!key) throw new Error('Usage: setApiKey("your-key-here")');
  PropertiesService.getUserProperties().setProperty('TJAI_API_KEY', key);
  Logger.log('API key set.');
}


// ============================================================
// Mail filters (docs/mail-filters.md)
// ============================================================
//
// A timer runs each enabled TJAI mail filter's Gmail query and reports the
// matching messages to TJAI, which messages the filter's subscribers about
// the new ones. Mail is only read: nothing is sent, labelled, archived or
// marked read. Only the subject, sender, date, Gmail snippet and link of a
// matching message leave the mailbox.

var TJAI_MAIL_FILTERS_URL = 'https://etaverse.com/tjai/api/mail-filters';
var TJAI_MAIL_FILTER_REPORT_URL = 'https://etaverse.com/tjai/api/mail-filters/report';
var MAIL_FILTER_MINUTES = 15;

/**
 * Run once from the script editor: installs the timer that runs
 * runMailFilters every MAIL_FILTER_MINUTES, replacing an earlier one.
 */
function installMailFilterTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'runMailFilters') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('runMailFilters').timeBased().everyMinutes(MAIL_FILTER_MINUTES).create();
  Logger.log('runMailFilters installed, every ' + MAIL_FILTER_MINUTES + ' minutes.');
}

/** The timer's function: every enabled filter is run and reported. */
function runMailFilters() {
  var filters = tjaiJson_('get', TJAI_MAIL_FILTERS_URL).filters || [];
  var account = Gmail.Users.getProfile('me').emailAddress;
  filters.forEach(function (f) {
    var report = { name: f.name, ok: true, messages: [] };
    try {
      report.messages = mailFilterMessages_(f.query, account);
    } catch (err) {
      report.ok = false;
      report.error = String((err && err.message) || err);
    }
    var answer = tjaiJson_('post', TJAI_MAIL_FILTER_REPORT_URL, report);
    console.log('mail filter ' + f.name + ': ' + answer.outcome +
                (answer.sent ? ', ' + answer.sent + ' sent' : ''));
  });
}

/** Every message matching a Gmail query: id, thread, subject, sender, date, snippet, link. */
function mailFilterMessages_(query, account) {
  var out = [];
  var pageToken;
  do {
    var page = Gmail.Users.Messages.list('me', { q: query, maxResults: 100, pageToken: pageToken });
    (page.messages || []).forEach(function (ref) {
      var msg = Gmail.Users.Messages.get('me', ref.id,
        { format: 'metadata', metadataHeaders: ['Subject', 'From'] });
      var headers = {};
      ((msg.payload && msg.payload.headers) || []).forEach(function (h) {
        headers[h.name.toLowerCase()] = h.value;
      });
      out.push({
        id: msg.id,
        thread_id: msg.threadId,
        subject: headers.subject || '',
        from: headers.from || '',
        date_ms: Number(msg.internalDate) || 0,
        snippet: msg.snippet || '',
        link: 'https://mail.google.com/mail/?authuser=' + encodeURIComponent(account) +
              '#all/' + msg.threadId
      });
    });
    pageToken = page.nextPageToken;
  } while (pageToken);
  return out;
}

/** A JSON call to TJAI with the add-on key; throws with TJAI's error on failure. */
function tjaiJson_(method, url, payload) {
  var options = {
    method: method,
    headers: { 'Authorization': 'Bearer ' + getApiKey_() },
    muteHttpExceptions: true
  };
  if (payload) {
    options.contentType = 'application/json';
    options.payload = JSON.stringify(payload);
  }
  var response = UrlFetchApp.fetch(url, options);
  var code = response.getResponseCode();
  var body;
  try {
    body = JSON.parse(response.getContentText());
  } catch (err) {
    throw new Error(url + ': HTTP ' + code + ' (non-JSON response)');
  }
  if (code !== 200 || body.status !== 'ok') {
    throw new Error(url + ': ' + (body.error || 'HTTP ' + code));
  }
  return body;
}
