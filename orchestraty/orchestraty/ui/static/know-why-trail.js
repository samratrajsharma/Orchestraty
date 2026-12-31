// orch ui: a finding's Why (the facts orch why gives) and a session's timeline (orch trail
// --session), added to the views app.js draws. It wraps four of app.js's functions: urlsFor, to
// read /api/why/<key> and /api/trail beside each view's own answer (same cache, same ETags);
// overlapView and sessionView, to add their section; overlapRow, so that each finding in the list
// opens at its Why. Everything reaches the page through textContent and DOM calls, as in app.js,
// with its components and classes; nothing is asked of any other site.
'use strict'

;(function () {
  const WHY_PATH = '/api/why/'
  const TRAIL_PATH = '/api/trail?session='
  const ROLES = { changer: 'made the change', receiver: 'is affected' }
  const KINDS = { here: 'a session here', cloud: 'a cloud agent’s branch', team: 'a teammate’s branch' }
  const NOTE_KINDS = { edit: 'before its next edit of the file', next: 'with its next step', stop: 'at the end of its turn',
    wake: 'to wake it while it waited for its user' }
  const TIED = { reflog: 'in its worktree', events: 'in a shared worktree, by its events',
    shared: 'in a shared worktree, given to each session there', branch: 'on its branch' }
  const SPANS = [['', 'All'], ['day', 'Last 24 hours'], ['hour', 'Last hour']]
  const MAX = 6                                     // names in one line, as notes list them

  // ---------------------------------------------------------------- what to read
  const baseUrls = urlsFor
  urlsFor = function (route, demo) {
    const want = baseUrls(route, demo)
    if (route.name !== 'overlap' || !route.params.has('why')) ui.whyShown = null       // the next visit scrolls again
    if (route.name === 'overlap') want.why = WHY_PATH + encodeURIComponent(route.key)
    if (route.name === 'session') {
      want.trail = TRAIL_PATH + encodeURIComponent(route.id) + (ui.trailSince ? '&since=' + encodeURIComponent(ui.trailSince) : '')
    }
    return want
  }

  // ---------------------------------------------------------------- the finding's view
  const baseOverlap = overlapView
  overlapView = function () {
    const out = baseOverlap()
    const f = ui.detail && ui.detail.finding
    if (!f) return out
    const e = ui.why && ui.why.key === f.key ? ui.why.why : null
    const card = whyCard(f, e)
    const at = out.findIndex((n) => n && n.dataset && n.dataset.anim === 'overdict')   // beside the label buttons
    out.splice(at < 0 ? out.length : at, 0, card)
    if (ui.route.params.has('why') && ui.whyShown !== f.key) {                       // opened from the list
      ui.whyShown = f.key
      requestAnimationFrame(() => card.scrollIntoView({ block: 'start', behavior: calm() ? 'auto' : 'smooth' }))
    }
    return out
  }

  const baseRow = overlapRow
  overlapRow = function (f) {
    const row = baseRow(f)
    row.setAttribute('href', '#/overlap/' + encodeURIComponent(f.key) + '?why=1')
    const tags = row.querySelector('.side-tags')
    if (tags) tags.insertBefore(h('span', { class: 'faint nowrap' }, 'Why'), tags.lastChild)
    return row
  }

  function fn (symbol) {
    const [file, name] = String(symbol || '').split('::')
    return name ? name + ' in ' + file : file
  }
  function sentence (text) {
    text = String(text || '')
    return text.slice(0, 1).toUpperCase() + text.slice(1) + (text.endsWith('.') ? '' : '.')
  }
  function listed (items, show) {
    const shown = items.slice(0, MAX).map(show).join(', ')
    return items.length > MAX ? shown + ' and ' + (items.length - MAX) + ' more' : shown
  }
  function named (id, fallback) {                    // as the rest of the page names a session
    return known[id] ? N(id) : fallback || N(id)
  }
  function block (title, ...kids) {
    return h('div', { class: 'kwt-block' }, h('h3', { class: 'h2' }, title), kids)
  }

  function whyCard (f, e) {
    const head = h('div', { class: 'section-head' }, h('h2', { class: 'h2', id: 'why-head' }, 'Why'), chip(f.rule),
      h('span', { class: 'grow' }), h('span', { class: 'faint' }, 'The same as orch why'))
    if (!e) {
      return h('section', { class: 'card pad stack kwt-why', 'data-anim': 'owhy', 'aria-labelledby': 'why-head' }, head,
        h('p', { class: 'meta' }, ui.why === null ? 'The record has no explanation of this finding now.' : 'Reading…'))
    }
    const names = {}
    for (const s of e.sessions || []) names[s.id] = s.name
    const who = (id) => named(id, names[id])
    return h('section', { class: 'card pad stack kwt-why', 'data-anim': 'owhy', 'aria-labelledby': 'why-head' }, head,
      h('div', { class: 'kwt-block' }, h('p', {}, e.rule + ', ' + e.rule_name + ': ' + e.rule_means + '.'),
        h('ul', { class: 'meta' }, (e.strength_why || []).map((w) => h('li', {}, sentence(w))))),
      block('The change', changeLines(e, who).map((line) => h('p', { class: 'meta' }, line))),
      block('The sessions', h('div', { class: 'kwt-sessions' }, (e.sessions || []).map((s) => sessionLine(s, who)))),
      block('Where they meet', (e.where || []).length
        ? h('div', { class: 'files' }, e.where.map((w) => h('div', { class: 'file' },
          h('div', { class: 'min0' }, code(w.file + (w.line ? ':' + w.line : '')), w.in ? h('span', { class: 'meta' }, ' in ' + w.in) : null),
          h('span', { class: 'faint' }, w.what + (w.session ? ', in the copy of ' + who(w.session) : '')))))
        : h('p', { class: 'meta' }, 'Nowhere the record names.')),
      block('What happened since', h('div', { class: 'steps' }, (e.history || []).map((x) => h('div', { class: 'step' },
        h('span', { class: 'pip ' + pipOf(x) }), h('div', {}, eventText(x, who)), h('time', { datetime: x.time }, stamp(x.time)))))),
      block('What would settle it', h('p', {}, e.settle)))
  }

  function changeLines (e, who) {
    const c = e.change || {}
    const rule = e.rule
    const reasons = (rs) => (rs || []).length ? ' (' + rs.join('; ') + ')' : ''
    if (rule === 'O3' || rule === 'O4' || rule === 'O6' || rule === 'S1') {
      const lines = [fn(c.symbol) + ': ' + (c.kind || 'changed') + (c.contract ? ', its contract ' + c.contract : '') + reasons(c.reasons) + '.']
      if (c.moved_to) lines.push('It moved to ' + fn(c.moved_to) + '.')
      if ((c.commits || []).length) lines.push('In the commits ' + listed(c.commits, (x) => x.slice(0, 12)) + '.')
      return lines
    }
    if (rule === 'O2') {
      return [fn(c.symbol) + ', changed by both:'].concat((c.by || []).map((b) => who(b.session) + ': ' + (b.kind || 'changed') +
        (b.contract && b.contract !== 'none' ? ', its contract ' + b.contract : '') + reasons(b.reasons) +
        (b.moved_to ? '; it moved to ' + fn(b.moved_to) : '')))
    }
    if (rule === 'O5') {
      return ['The route ' + c.route + ', handled by ' + fn(c.symbol) + ':'].concat((c.by || []).map((b) => who(b.session) + ': ' +
        (b.kind || 'changed') + (b.from ? ' from ' + b.from : '') + (b.to ? ' to ' + b.to : '')))
    }
    if (rule === 'O1') return [c.file + ': ' + (c.by || []).map((b) => who(b.session) + ' ' + (b.kind || 'changed') + ' it').join(', ') + '.']
    if (rule === 'O7') {
      return [(c.symbol ? fn(c.symbol) : c.file) + ', named by both:'].concat((c.by || []).map((b) => who(b.session) + ': ' +
        (b.kind || 'declared') + (b.named ? ' ' + b.named : '')))
    }
    if (rule === 'W1') return ['No change of code: both work in the folder ' + c.worktree + '.']
    return [sentence(e.what)]
  }

  function sessionLine (s, who) {
    const what = (s.kind === 'here' ? agentName(s.agent) + ' here' : KINDS[s.kind] || s.kind) +
      (s.kind === 'here' && s.branch ? ' · branch ' + s.branch : '')
    const bits = [h('b', {}, who(s.id)), ROLES[s.role] ? h('span', { class: 'meta' }, ROLES[s.role]) : null,
      h('span', { class: 'meta' }, what), chip(s.live ? 'Live' : 'Ended', s.live ? 'brand' : '')]
    if (s.ticket) bits.push(h('span', { class: 'faint' }, s.ticket))
    const declared = (s.declared || []).map((d) => 'declared ' + listed(d.paths.concat(d.symbols.map(symName)), String))
    const claimed = (s.claimed || []).map((c) => 'claimed ' + c.target + (c.informs ? ' (it only informs)' : ''))
    return h('div', { class: 'kwt-session' }, bits, declared.concat(claimed).map((t) => h('span', { class: 'faint' }, t)))
  }

  function pipOf (x) {
    if (x.event === 'finding_opened') return 'strong'
    if (x.event === 'finding_resolved') return 'ok'
    return x.event.startsWith('note_') ? 'brand' : ''
  }
  function eventText (x, who) {
    switch (x.event) {
      case 'finding_opened': return x.again ? 'Seen again' : 'First seen'
      case 'finding_resolved': return 'Resolved: it no longer holds'
      case 'note_written': return 'Note written for ' + who(x.session) + ', ' + (NOTE_KINDS[x.note_kind] || x.note_kind)
      case 'note_delivered': return who(x.session) + ' got the note'
      case 'note_withdrawn': return 'The note for ' + who(x.session) + ' was taken back'
      case 'together_checked': return 'Together check: ' + x.result + ((x.conflicts || []).length ? ' (in conflict: ' + listed(x.conflicts, String) + ')' : '')
      case 'labelled': return 'You said: ' + x.verdict
      default: return x.event
    }
  }

  // ---------------------------------------------------------------- the session's view
  const baseSession = sessionView
  sessionView = function () {
    const out = baseSession()
    const s = ui.detail && ui.detail.session
    if (!s) return out
    const t = ui.trail && ui.trail.trail && ui.trail.trail.session.session === s.id ? ui.trail.trail : null
    const at = out.findIndex((n) => n && n.dataset && n.dataset.key === 'sess-more')   // before the experts' details
    out.splice(at < 0 ? out.length : at, 0, timeline(t))
    return out
  }

  function spans () {
    return h('div', { class: 'seg', role: 'group', 'aria-label': 'Since' }, SPANS.map(([id, text]) =>
      h('button', { type: 'button', 'aria-pressed': String((ui.trailSpan || '') === id), 'data-key': 'tspan:' + id,
        onclick: () => {
          ui.trailSpan = id
          ui.trailSince = id ? new Date(Date.now() - (id === 'day' ? 86400e3 : 3600e3)).toISOString() : ''
          refresh()
        } }, text)))
  }

  function timeline (t) {
    const steps = t ? t.story : null
    const body = !t ? h('p', { class: 'meta' }, 'Reading…')
      : steps.length ? h('div', { class: 'card feed kwt-timeline' }, steps.map(stepItem))
        : empty('Nothing in this time', 'The record has nothing this session did since then.')
    return h('section', { class: 'section', 'data-anim': 'strail' }, sectionHead('Its timeline', steps ? steps.length : null, spans()), body)
  }

  function when (iso) {
    return h('time', { datetime: iso, title: localDateTime(iso, true) }, today(iso) ? clock(iso) : localDateTime(iso))
  }
  function about (x) {
    return x ? h('a', { href: '#/overlap/' + encodeURIComponent(x.key) + '?why=1' }, x.what) : 'a note'
  }

  function stepItem (st) {
    const [ic, cls, text] = stepWords(st)
    return h('div', { class: 'item' }, when(st.time), h('span', { class: 'kind' + (cls ? ' ' + cls : '') }, icon(ic, 'sm')),
      h('div', { class: 'min0' }, text))
  }

  function stepWords (st) {
    switch (st.kind) {
      case 'started': return ['play', '', st.again ? 'Started again' : 'Started']
      case 'ended': return ['minus', '', 'Ended' + (st.why ? ': ' + st.why : '')]
      case 'edits': return ['change', '', ['Edited ' + plural(st.files.length, 'file', 'files') + ': ' +
        listed(st.files, (x) => x.path + (x.edits > 1 ? ' (' + x.edits + ')' : '')),
      st.until && st.until !== st.time ? h('span', { class: 'faint' }, ' until ' + clock(st.until)) : null]]
      case 'commit': return ['check', '', ['Committed ', code(String(st.commit).slice(0, 12)), ' ' + (TIED[st.how] || st.how)]]
      case 'note': return ['note', 'note', ['Got a note: ', st.finding ? about(st.finding) : st.claim && st.claim.target ? 'a claim on ' + st.claim.target : 'a claim',
        h('span', { class: 'faint' }, st.acted_on ? ' · acted on' : ' · not acted on')]]
      case 'finding_opened': return ['overlap', st.finding.strength === 'strong' ? 'strong' : '', [st.finding.strength + ' ' + st.finding.rule + ' found: ', about(st.finding),
        (st.finding.with || []).length ? ' with ' + listed(st.finding.with, (w) => named(w.session, w.name)) : '']]
      case 'finding_resolved': return ['done', '', [st.finding.rule + ' resolved: ', about(st.finding)]]
      case 'declared': return ['steer', '', 'Declared ' + listed((st.paths || []).concat((st.symbols || []).map(symName)), String)]
      case 'claimed': return ['lock', '', 'Claimed ' + st.target + (st.hard ? ', hard' : '') + (st.informs ? ' (it only informs)' : '')]
      case 'claim_ended': return ['lock', '', 'Its claim on ' + st.target + ' ended' + (st.why ? ': ' + st.why : '')]
      case 'handoff': return ['users', '', 'Handed off (orch handoff)']
      case 'ready': return ['push', '', ['Branch ', code(st.branch), ' ready: ' + st.how + (st.commit ? ' at ' : ''), st.commit ? code(st.commit.slice(0, 12)) : null]]
      case 'merged': return ['merge', '', ['Branch ', code(st.branch), ' merged' + (st.into ? ' into ' + st.into : '') + (st.how ? ' (' + st.how + ')' : '')]]
      default: return ['activity', '', st.kind]
    }
  }
})()
