/**
 * ALANA PRO BOOKING
 * Shows the open times on your Google Calendar and books calls into it.
 * Setup: script.google.com > New project > paste this > Services + > Google Calendar API > Add >
 * run "setup" once > Deploy > New deployment > Web app > Execute as: Me > Who has access: Anyone.
 * After any change here: Deploy > Manage deployments > pencil > Version: New version > Deploy.
 */

/* ---- CHANGE THESE WHENEVER YOU WANT ---- */
var HOURS = {            // hours you take calls, 24-hour clock, Florida time. Remove a day to close it.
  Mon: ['10:00', '17:00'],
  Tue: ['10:00', '17:00'],
  Wed: ['10:00', '17:00'],
  Thu: ['10:00', '17:00'],
  Fri: ['10:00', '17:00']
};
var NOTICE_HOURS = 24;   // nobody can book sooner than this
var DAYS_AHEAD = 21;     // how far ahead people can book
var GAP_MINUTES = 15;    // breathing room around everything on your calendar
var CALLS = {
  paid: { name: 'Page Glow-Up Call', minutes: 45, price: '$155' },
  free: { name: 'Free Package Call', minutes: 15, price: '' }
};
var LABEL = '97305138-f921-4e6e-bbd4-50291a4a80b6';   // the pink Cherry Blossom label on your calendar. '' for no color
/* ---------------------------------------- */

var TZ = 'America/New_York', CAL = 'primary', STEP = 30, MAX_HOLDS = 6, MAX_NEW_PER_DAY = 12, MAX_FORMS_PER_DAY = 40, KEEP_FOR_APPLICATIONS = 30;

/** Run this once from the editor. It asks for permission and lists your next open times. */
function setup() {
  Object.keys(CALLS).forEach(function (k) {
    var d = openTimes_(k, new Date());
    Logger.log(CALLS[k].name + ': ' + (d.length ? d.slice(0, 3).map(function (x) { return x.d + ' ' + x.t.join(', '); }).join(' | ') : 'no open times'));
  });
  Logger.log('Emails you can still send today: ' + MailApp.getRemainingDailyQuota());
}

function doGet(e) {
  var p = (e && e.parameter) || {};
  if (p.review) return reviewPage_(String(p.review), String(p.key || ''));
  if (!own_(CALLS, p.type)) return json_({ ok: false, error: 'type' });
  try { return json_({ ok: true, days: openTimes_(p.type, new Date()) }); }
  catch (err) { console.error(err); return json_({ ok: false, error: 'calendar' }); }
}

function doPost(e) {
  var b;
  try { b = JSON.parse(e.postData.contents); } catch (err) { return json_({ ok: false, error: 'bad' }); }
  if (!b || typeof b !== 'object') return json_({ ok: false, error: 'bad' });
  if (b.website) return json_({ ok: true, status: b.type === 'free' ? 'booked' : 'held' });   // hidden field only bots fill in
  if (b.type === 'form') return form_(b);
  if (!own_(CALLS, b.type)) return json_({ ok: false, error: 'type' });
  var who = {
    name: clean_(b.name, 60).replace(/[^\p{L}\p{M}\p{N} .,'’&-]/gu, '').trim(),
    email: clean_(b.email, 120).toLowerCase(),
    ig: clean_(b.ig, 60), want: clean_(b.want, 300), found: clean_(b.found, 120)
  };
  if (!who.name || !/^[^\s@,;<>"]+@[^\s@,;<>"]+\.[^\s@,;<>"]+$/.test(who.email)) return json_({ ok: false, error: 'details' });

  var lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) return json_({ ok: false, error: 'busy' });
  try {
    var now = new Date(), day = String(b.d), time = String(b.t);
    var open = openTimes_(b.type, now).some(function (x) { return x.d === day && x.t.indexOf(time) > -1; });
    if (!open) return json_({ ok: false, error: 'taken' });
    var mine = bookings_(now);
    if (mine.some(function (x) { return x.email === who.email && x.type === b.type; })) return json_({ ok: false, error: 'already' });
    if (b.type === 'paid' && mine.filter(function (x) { return x.status === 'held'; }).length >= MAX_HOLDS) return json_({ ok: false, error: 'full' });
    if (mine.filter(function (x) { return now - x.created < 864e5; }).length >= MAX_NEW_PER_DAY) return json_({ ok: false, error: 'full' });

    var call = CALLS[b.type], start = at_(day, time), key = Utilities.getUuid(), paid = b.type === 'paid';
    var ev = {
      summary: (paid ? 'UNPAID HOLD: ' : '') + call.name + ' with ' + who.name,
      start: { dateTime: start.toISOString(), timeZone: TZ },
      end: { dateTime: new Date(start.getTime() + call.minutes * 6e4).toISOString(), timeZone: TZ },
      extendedProperties: { private: { ap: '1', type: b.type, status: paid ? 'held' : 'booked', email: who.email, key: key } }
    };
    if (!paid) invite_(ev, who.email, key);
    ev = Calendar.Events.insert(ev, CAL, { conferenceDataVersion: 1, sendUpdates: paid ? 'none' : 'all' });
    color_(ev.id);
    tellMalia_(call, who, start, paid, paid ? ScriptApp.getService().getUrl() + '?review=' + encodeURIComponent(ev.id) + '&key=' + key : '');
    return json_({ ok: true, status: paid ? 'held' : 'booked' });
  } catch (err) {
    console.error(err);
    return json_({ ok: false, error: 'calendar' });
  } finally { lock.releaseLock(); }
}

/** Website forms and the client portal: emails you the answers. The site falls back to FormSubmit if this fails. */
function form_(b) {
  var email = clean_(b.email, 120), subject = clean_(b.subject, 150);
  var portal = /^(Plan (pick|note|extra|filmed): |Ad report: |Portal reset request$)/.test(subject);
  if (!Array.isArray(b.fields) || !b.fields.length) return json_({ ok: false, error: 'details' });
  if (!portal && !/^[^\s@,;<>"]+@[^\s@,;<>"]+\.[^\s@,;<>"]+$/.test(email)) return json_({ ok: false, error: 'details' });
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) return json_({ ok: false, error: 'busy' });
  try {
    if (portal) {
      if (MailApp.getRemainingDailyQuota() <= KEEP_FOR_APPLICATIONS) return json_({ ok: false, error: 'full' });   // the portal saves it and tries again later
      MailApp.sendEmail({ to: Session.getEffectiveUser().getEmail(), name: 'Alana Pro portal', subject: subject, body: lines_(b.fields, 100000) });
      return json_({ ok: true });
    }
    var store = PropertiesService.getScriptProperties(), today = Utilities.formatDate(new Date(), TZ, 'yyyy-MM-dd');
    var seen = (store.getProperty('forms') || '').split('|'), count = seen[0] === today ? +seen[1] : 0;
    if (count >= MAX_FORMS_PER_DAY) return json_({ ok: false, error: 'full' });
    MailApp.sendEmail({ to: 'malia@alanapro.com', cc: Session.getEffectiveUser().getEmail(), replyTo: email, name: 'Alana Pro website',
      subject: subject || 'AlanaPro Application', body: lines_(b.fields, 3000) });
    store.setProperty('forms', today + '|' + (count + 1));
    return json_({ ok: true });
  } catch (err) {
    console.error(err);
    return json_({ ok: false, error: 'mail' });
  } finally { lock.releaseLock(); }
}
/** One "Name: answer" line each. Line breaks inside an answer become \n, so an answer can't pretend to be another field. */
function lines_(fields, max) {
  return fields.slice(0, 60).filter(Array.isArray).map(function (f) {
    return clean_(f[0], 80) + ': ' + clean_(String(f[1] == null ? '' : f[1]).trim().replace(/\r\n|\r|\n/g, '\\n'), max);
  }).join('\n');
}

/** Called by the buttons on the review page. Does nothing without the private key from your email. */
function decide(id, key, action) {
  var lock = LockService.getScriptLock(); lock.waitLock(15000);
  try {
    var ev = held_(id, key);
    if (!ev) return 'This link isn’t valid, or the hold was already removed.';
    var p = ev.extendedProperties.private;
    if (p.status !== 'held') return 'Already confirmed. Nothing changed.';
    if (action === 'release') { Calendar.Events.remove(CAL, id, { sendUpdates: 'none' }); return 'Released. That time is open again.'; }
    if (action !== 'confirm') return 'Nothing changed.';
    p.status = 'booked';
    var patch = { summary: ev.summary.replace('UNPAID HOLD: ', ''), extendedProperties: { private: p } };
    invite_(patch, p.email, p.key);
    Calendar.Events.patch(patch, CAL, id, { conferenceDataVersion: 1, sendUpdates: 'all' });
    return 'Confirmed. They’ll get a calendar invite with the video link.';
  } finally { lock.releaseLock(); }
}

/* ---- helpers (the underscore keeps them private) ---- */
function own_(o, k) { return typeof k === 'string' && Object.prototype.hasOwnProperty.call(o, k); }
function clean_(v, n) { return String(v == null ? '' : v).replace(/[\u0000-\u001f\u007f]+/g, ' ').trim().slice(0, n); }
function json_(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }
function at_(day, time) { return Utilities.parseDate(day + ' ' + time, TZ, 'yyyy-MM-dd HH:mm'); }
function mins_(t) { var a = t.split(':'); return a[0] * 60 + +a[1]; }

/** Colors the event. Separate from the booking, so a deleted label can never lose a call. */
function color_(id) {
  if (!LABEL) return;
  try { Calendar.Events.patch({ eventLabelId: LABEL }, CAL, id, { eventLabelVersion: 1, sendUpdates: 'none' }); }
  catch (err) { console.error(err); }
}

function invite_(ev, email, key) {
  ev.attendees = [{ email: email }];
  ev.description = 'Please tap Yes on this invite so I know you’re coming. Join with the video link in it when it’s time. Need to change the time? Reply to this email.';
  ev.conferenceData = { createRequest: { requestId: key, conferenceSolutionKey: { type: 'hangoutsMeet' } } };
}

function openTimes_(type, now) {
  var len = CALLS[type].minutes, first = now.getTime() + NOTICE_HOURS * 36e5, out = [];
  var last = new Date(now.getTime() + (DAYS_AHEAD + 1) * 864e5);
  var res = Calendar.Freebusy.query({ timeMin: now.toISOString(), timeMax: last.toISOString(), items: [{ id: CAL }] }).calendars[CAL];
  if (!res || (res.errors && res.errors.length)) throw new Error('Could not read the calendar');
  var busy = (res.busy || []).map(function (b) { return [Date.parse(b.start) - GAP_MINUTES * 6e4, Date.parse(b.end) + GAP_MINUTES * 6e4]; });
  var today = Utilities.formatDate(now, TZ, 'yyyy-MM-dd').split('-');
  for (var i = 0; i <= DAYS_AHEAD; i++) {
    var noon = new Date(Date.UTC(+today[0], today[1] - 1, +today[2] + i, 12));
    var hrs = HOURS[['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][noon.getUTCDay()]];
    if (!hrs) continue;
    var day = noon.toISOString().slice(0, 10), times = [];
    for (var m = mins_(hrs[0]); m + len <= mins_(hrs[1]); m += STEP) {
      var t = ('0' + Math.floor(m / 60)).slice(-2) + ':' + ('0' + m % 60).slice(-2);
      var s = at_(day, t).getTime(), e = s + len * 6e4;
      if (s >= first && !busy.some(function (b) { return s < b[1] && e > b[0]; })) times.push(t);
    }
    if (times.length) out.push({ d: day, t: times });
  }
  return out;
}

function bookings_(now) {
  var r = Calendar.Events.list(CAL, { privateExtendedProperty: 'ap=1', timeMin: now.toISOString(), singleEvents: true, maxResults: 250 });
  return (r.items || []).map(function (e) {
    var p = e.extendedProperties.private;
    return { email: p.email, type: p.type, status: p.status, created: Date.parse(e.created) };
  });
}

function held_(id, key) {
  try {
    var ev = Calendar.Events.get(CAL, id), p = ev.extendedProperties && ev.extendedProperties.private;
    return ev.status !== 'cancelled' && p && p.ap === '1' && key && p.key === key ? ev : null;
  } catch (err) { return null; }
}

function tellMalia_(call, who, start, paid, link) {
  var when = Utilities.formatDate(start, TZ, "EEEE, MMMM d 'at' h:mm a");
  var lines = [call.name + ' with ' + who.name, when + ' (Florida time)', '', 'Email: ' + who.email, 'Instagram: ' + (who.ig || 'not given'),
    'Wants more of: ' + (who.want || 'not given'), 'Found you through: ' + (who.found || 'not given'), ''];
  lines.push(paid
    ? 'This time is on hold, not confirmed. Check that their ' + call.price + ' came in on Squarespace, then open this link to confirm it or let the time go:\n' + link
    : 'It’s confirmed. They got a calendar invite with the video link.');
  try {
    MailApp.sendEmail({ to: Session.getEffectiveUser().getEmail(), replyTo: who.email, name: 'Alana Pro booking',
      subject: (paid ? 'Check payment: ' : 'New call: ') + who.name + ', ' + when, body: lines.join('\n') });
  } catch (err) { console.error(err); }   // the booking is already on the calendar
}

function reviewPage_(id, key) {
  var ev = held_(id, key), t = HtmlService.createTemplate(
    '<!DOCTYPE html><style>body{font:18px/1.5 Arial,sans-serif;max-width:520px;margin:40px auto;padding:0 20px}button{display:block;width:100%;font:bold 18px Arial;padding:16px;margin:12px 0;border-radius:99px;border:2px solid #141416;background:#fff;cursor:pointer}.p{background:#fd0182;border-color:#fd0182;color:#fff}</style>' +
    '<h2><?= title ?></h2><p><?= when ?></p><p id="m"><?= note ?></p><? if (show) { ?><div id="b"><button class="p" onclick="go(\'confirm\')">They paid, confirm it</button><button onclick="go(\'release\')">Not paid, let the time go</button></div>' +
    '<script>function go(a){var b=document.getElementById("b"),m=document.getElementById("m");b.style.display="none";m.textContent="Working...";google.script.run.withSuccessHandler(function(r){m.textContent=r}).withFailureHandler(function(){m.textContent="That didn\\u2019t work. Please try again.";b.style.display=""}).decide(<?!= args ?>,a)}</script><? } ?>');
  t.show = !!ev && ev.extendedProperties.private.status === 'held';
  t.title = ev ? ev.summary.replace('UNPAID HOLD: ', '') : 'Hold not found';
  t.when = ev ? Utilities.formatDate(new Date(ev.start.dateTime), TZ, "EEEE, MMMM d 'at' h:mm a") : '';
  t.note = t.show ? 'Check that their payment came in on Squarespace first.' : ev ? 'This call is already confirmed.' : 'This link isn’t valid, or the hold was already removed.';
  t.args = t.show ? JSON.stringify(id).replace(/</g, '\\u003c') + ',' + JSON.stringify(key).replace(/</g, '\\u003c') : '"",""';
  return t.evaluate().setTitle('Alana Pro booking').addMetaTag('viewport', 'width=device-width, initial-scale=1');
}
