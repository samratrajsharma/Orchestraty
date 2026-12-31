// orch ui: three views added to the dashboard app.js draws. Review gives orch review's order with
// its reasons, Merge plan orch merge-plan's steps with the check after each, and Digest orch digest
// of today or of one of the seven days before. They show what the commands say; they never decide,
// merge or run anything. The pages join app.js's PAGES (the navigation and the palette) and their
// icons its ICONS, and three of its functions are wrapped: parseRoute for their routes, urlsFor to
// read /api/review, /api/merge-plan and /api/digest through its load() (its cache and ETags), and
// homeView, which render() falls back to for a route it does not know. Everything is drawn with
// app.js's components, as text; nothing is asked of any other site.
'use strict'

;(function () {
  const EVERY_MS = 15000            // the plans read git: asked again at most this often, or on a refresh
  const DAY = /^\d{4}-\d{2}-\d{2}$/
  const MAX = 6                     // names in one line, as orch merge-plan lists them
  const VIEWS = { review: reviewView, 'merge-plan': planView, digest: digestView }
  const KEYS = { review: 'review', 'merge-plan': 'plan', digest: 'digest' }
  const asked = {}                  // ui's key -> { url, at }: when its endpoint was last asked

  Object.assign(ICONS, {
    review: 'M6 3.5h9l3 3v14H6ZM9 10h6M9 13.5h6M9 17h3.5',
    plan: 'M5 4.5h3v3H5ZM5 16.5h3v3H5ZM6.5 7.5v9M11 6h8M11 18h8M11 12h5',
    digest: 'M4.5 6h15v14h-15ZM4.5 10h15M8.5 3.5v4M15.5 3.5v4'
  })
  PAGES.push(['review', 'Review', 'review', null], ['merge-plan', 'Merge plan', 'plan', null], ['digest', 'Digest', 'digest', null])

  // ---------------------------------------------------------------- routes and what to read
  const baseRoute = parseRoute
  parseRoute = function () {
    const route = baseRoute()
    if (route.name !== 'home') return route
    const raw = location.hash.replace(/^#/, '')
    const cut = raw.indexOf('?')
    const name = (cut < 0 ? raw : raw.slice(0, cut)).split('/').filter(Boolean)[0]
    return VIEWS[name] ? { name, params: route.params } : route
  }

  function localDay (d) {
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0')
  }
  function dayAsked (route) {                       // ?day=, a day up to today; else today's digest
    const day = (route && route.params && route.params.get('day')) || ''
    return DAY.test(day) && day <= localDay(new Date()) ? day : ''
  }
  function urlOf (route) {
    if (route.name === 'review') return '/api/review'
    if (route.name === 'merge-plan') return '/api/merge-plan'
    return '/api/digest' + (dayAsked(route) ? '?day=' + dayAsked(route) : '')
  }

  const baseUrls = urlsFor
  urlsFor = function (route, demo) {
    const want = baseUrls(route, demo)
    const key = KEYS[route.name]
    if (key) {
      const url = urlOf(route)
      const last = asked[key]
      if (ui.dirty || !last || last.url !== url || Date.now() - last.at > EVERY_MS) {
        want[key] = url
        asked[key] = { url, at: Date.now() }
      }
    }
    return want
  }

  const baseHome = homeView
  homeView = function () {
    const view = ui.route && VIEWS[ui.route.name]
    return view ? view() : baseHome()
  }

  // ---------------------------------------------------------------- pieces
  function copyButton (command) {
    return h('button', { type: 'button', class: 'btn', onclick: () => copyText(command) }, icon('copy', 'sm'), 'Copy ' + command)
  }
  function reading () {
    return [h('div', { class: 'skel' }), h('div', { class: 'skel tall' })]
  }
  function listed (items) {                         // a.py, b.py and c.py; past MAX, how many more
    if (items.length > MAX) return items.slice(0, MAX).join(', ') + ' and ' + (items.length - MAX) + ' more'
    return items.length < 2 ? items.join('') : items.slice(0, -1).join(', ') + ' and ' + items[items.length - 1]
  }
  function joined (nodes, between, last) {
    return nodes.flatMap((n, i) => (i === 0 ? [n] : [i === nodes.length - 1 ? last || between : between, n]))
  }
  function symbolText (symbol) {                    // charge in a.py
    const s = String(symbol || '')
    const cut = s.indexOf('::')
    return cut < 0 ? s : s.slice(cut + 2) + ' in ' + s.slice(0, cut)
  }
  function shown (list) {                           // the repositories the page shows now
    return (list || []).filter((r) => inChosen(r.repository.common_dir))
  }
  function defaultOf (r) {
    return (r.defaults || [])[0] ? r.defaults[0].name : 'the default branch'
  }
  function branchLink (b) {                         // a branch, opening the view of a session on it
    const sid = (b.sessions || []).find((id) => known[id])
    return sid ? h('a', { href: '#/session/' + encodeURIComponent(sid) }, b.name) : b.name
  }
  function noBranches () {
    return empty('No open branches', 'No session’s branch has work that is not on its default branch yet.')
  }
  function repository (r, anim, count, body) {
    const unread = r.error ? [] : r.unread || []
    return h('section', { class: 'section', 'data-anim': anim + ':' + r.repository.common_dir },
      sectionHead(r.repository.name, r.error ? null : count),
      r.error ? h('div', { class: 'notice bad' }, r.error) : body,
      unread.length ? h('p', { class: 'faint' }, unread.map((u) => 'Not read: ' + u.name + ' (' + u.why + ').').join(' ')) : null)
  }

  // ---------------------------------------------------------------- Review
  function reviewView () {
    learn(sessionsById())
    if (!allRepos().length) return [pageHead('Review'), noRepos()]
    const out = [pageHead('Review', 'The open branches, highest review risk first, with the facts that put each there. It shows; you decide.',
      copyButton('orch review'))]
    if (!ui.review) return out.concat(reading())
    const list = shown(ui.review.repositories)
    if (!list.length) return out.concat(noBranches())
    for (const r of list) {
      const bs = r.branches || []
      out.push(repository(r, 'rv', bs.length, bs.length
        ? [bs.map((b) => reviewRow(r, b)), formula(r)]
        : empty('No open branches', 'No session’s branch has work that is not on ' + defaultOf(r) + ' yet.')))
    }
    return out
  }

  function reviewRow (r, b) {
    const size = b.size || { files: 0, added: 0, removed: 0 }
    const facts = 'tip ' + String(b.tip || '').slice(0, 8) + ', base ' + (String(b.base || '').slice(0, 8) || 'none') + '; ' +
      plural(size.files, 'file', 'files') + ', +' + size.added + ' -' + size.removed + ' lines; last change ' +
      (b.last_change ? localDateTime(b.last_change) : 'unknown') + '; ' + reviewAgents(b)
    return h('div', { class: 'card order kp-order', 'data-anim': 'rv:' + r.repository.common_dir + ':' + b.key },
      h('span', { class: 'n' }, String(b.rank)),
      h('div', { class: 'min0 kp-lines' }, h('b', {}, branchLink(b)), h('div', { class: 'meta' }, b.why),
        b.parent ? h('div', { class: 'meta' }, 'Based on ' + b.parent.name + ': review that first.') : null,
        h('div', { class: 'faint' }, facts),
        (b.unread || []).length ? h('div', { class: 'faint' }, 'Not read: ' + b.unread.join('; ') + '.') : null),
      chip('Risk ' + b.risk))
  }

  function reviewAgents (b) {                       // as orch review names who works on a branch
    const names = (b.agents || []).map(agentName)
    if (b.kind === 'cloud') return 'a cloud agent’s branch'
    if (b.kind === 'team') return 'a teammate’s branch' + (names.length ? ' (' + names.join(', ') + ')' : '')
    return names.join(', ') + ' (' + plural((b.sessions || []).length, 'session', 'sessions') + ')'
  }

  function formula (r) {
    return h('details', { 'data-key': 'rv-formula:' + r.repository.common_dir },
      h('summary', {}, icon('next', 'sm'), 'How the risk is counted'),
      h('ul', { class: 'meta kp-items' }, (r.formula || []).map((f) => h('li', {}, f.points + ' for ' + f.for))),
      h('p', { class: 'faint' }, 'Ties: the oldest last change first, then by name.'))
  }

  // ---------------------------------------------------------------- Merge plan
  function planView () {
    learn(sessionsById())
    if (!allRepos().length) return [pageHead('Merge plan'), noRepos()]
    const out = [pageHead('Merge plan', 'The order to merge the open branches in, and what to check after each step. It advises; you merge.',
      copyButton('orch merge-plan'))]
    if (!ui.plan) return out.concat(reading())
    const list = shown(ui.plan.repositories)
    if (!list.length) return out.concat(noBranches())
    for (const r of list) {
      const steps = r.steps || []
      out.push(repository(r, 'mp', r.branches, steps.length
        ? [h('p', { class: 'meta' }, 'Into ' + defaultOf(r) + ': ' + plural(r.branches, 'open branch', 'open branches') + ' in ' +
            plural(steps.length, 'step', 'steps') + '.'), steps.map((s) => stepRow(r, s))]
        : empty('No open branches', 'Nothing to merge into ' + defaultOf(r) + ': no session’s branch has work that is not on it yet.')))
    }
    return out
  }

  function stepRow (r, s) {
    const bs = s.branches
    const lines = []
    if (s.together) {
      lines.push(h('b', {}, joined(bs.map(branchLink), ', ', ' and '), ', together'))
      lines.push(h('div', { class: 'meta' }, s.why_together.map((w) => because(w, w.name)).join('; ') + '. Merge them together, or agree first.'))
      for (const b of bs) lines.push(changes(b, b.name + ' '))
    } else {
      const b = bs[0]
      lines.push(h('b', {}, branchLink(b)), h('div', { class: 'meta' }, planAgents(b) + (b.ready ? '; ready ' + localDateTime(b.ready) : '')))
      lines.push(changes(b, ''))
    }
    lines.push(h('div', {}, checkLine(s.check)))
    for (const u of s.update) {
      lines.push(h('div', { class: 'meta' }, 'Then update ' + u.name + ' before it merges: ' + u.why.map((w) => because(w, 'it')).join('; ') + '.'))
    }
    return h('div', { class: 'card order kp-order', 'data-anim': 'mp:' + r.repository.common_dir + ':' + bs.map((b) => b.key).join(',') },
      h('span', { class: 'n' }, String(s.step)), h('div', { class: 'min0 kp-lines' }, lines),
      s.together ? chip('Together', 'medium') : s.step === 1 ? chip('First', 'ok') : null)
  }

  function because (w, subject) {                   // why a branch goes after another
    return w.based_on ? subject + ' is based on ' + w.of.name
      : subject + ' uses ' + listed(w.uses.map(symbolText)) + ', which ' + w.of.name + ' changes'
  }
  function changes (b, who) {                       // what a branch changes: its files, its contract changes
    const status = { A: ' (added)', D: ' (deleted)' }
    const files = b.files || []
    const out = [h('div', { class: 'meta' }, files.length
      ? who + 'changes ' + plural(files.length, 'file', 'files') + ': ' + listed(files.map((f) => f.path + (status[f.status] || '')))
      : who + 'changes no file the record names')]
    for (const c of b.contracts || []) {
      const reasons = (c.reasons || []).filter((x) => x !== 'removed')
      out.push(h('div', { class: 'faint' }, symbolText(c.symbol) + ': ' + (c.kind === 'removed' ? 'removed' : c.contract) +
        (reasons.length ? ' (' + reasons.join('; ') + ')' : '') +
        ((c.used_by || []).length ? ', used by ' + listed(c.used_by) : ', used by nothing here')))
    }
    return out
  }
  function planAgents (b) {                         // as orch merge-plan names who works on a branch
    const names = (b.agents || []).map(agentName).join(', ')
    if (b.kind === 'cloud') return 'a cloud agent'
    if (b.kind === 'team') return 'a teammate’s' + (names ? ': ' + names : '')
    return names || '?'
  }
  function checkLine (c) {
    if (c.together) return ['Then run ', code(c.command), ', the together check’s command for this repository.']
    const tests = c.test_files || []
    if (!tests.length) return 'Then run your tests (no test calls what it changes).'
    const named = joined(tests.slice(0, MAX).map(code), ', ', tests.length > MAX ? ', ' : ' and ')
    return ['Then run your tests, at least ', named, tests.length > MAX ? ' and ' + (tests.length - MAX) + ' more' : '',
      ': they call what it changes.']
  }

  // ---------------------------------------------------------------- Digest
  function dayWords (day, i) {
    if (i === 0) return 'Today'
    if (i === 1) return 'Yesterday'
    return new Date(day + 'T12:00:00').toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' })
  }
  function dayPicker (d, day) {
    return h('div', { class: 'row-flex' },
      h('div', { class: 'filters', role: 'group', 'aria-label': 'Day' }, d.days.map((x, i) =>
        h('button', { type: 'button', class: 'filter', 'aria-pressed': String(x === day), 'data-key': 'day:' + x, title: x,
          onclick: () => go(i === 0 ? '#/digest' : '#/digest?day=' + x) }, dayWords(x, i)))),
      h('span', { class: 'grow' }),
      h('button', { type: 'button', class: 'btn sm quiet', onclick: () => copyText('orch digest --day ' + day) },
        icon('copy', 'sm'), 'Copy orch digest --day ' + day))
  }
  function parts (line) {                           // a name from the record, or a command, as code
    return line.map((p) => p.name ? code(p.text) : p.text)
  }

  function digestView () {
    learn(sessionsById())
    if (!allRepos().length) return [pageHead('Digest'), noRepos()]
    const d = ui.digest
    const day = dayAsked(ui.route) || (d && d.days[0])
    const out = [pageHead('Digest', 'One summary of a day of the sessions’ work, in place of many pings. The same as orch digest.')]
    if (d) out.push(dayPicker(d, day))
    if (!d || d.day !== day) return out.concat(reading())
    if (d.empty) return out.concat(empty(d.title, d.nothing))
    const list = d.repositories.filter((r) => inChosen(r.common_dir))
    const said = list.filter((r) => !r.quiet)
    const quiet = list.filter((r) => r.quiet).map((r) => r.name)
    if (!said.length) return out.concat(empty(d.title, 'Nothing happened in ' + (quiet.length ? listed(quiet) : 'the projects shown') + '.'))
    out.push(h('p', { class: 'meta', 'data-anim': 'dg-title:' + d.day }, d.title + ', from 00:00 to 24:00, local time.'))
    for (const r of said) {
      out.push(h('section', { class: 'section', 'data-anim': 'dg:' + d.day + ':' + r.common_dir }, sectionHead(r.name),
        h('div', { class: 'card pad kp-digest' }, r.nothing ? h('p', { class: 'meta' }, 'Nothing happened.') : null,
          r.sections.map((s) => h('div', { class: 'kp-lines' }, h('b', {}, parts(s.summary)),
            s.items.length ? h('ul', { class: 'meta kp-items' }, s.items.map((item) => h('li', {}, parts(item)))) : null)))))
    }
    if (quiet.length) out.push(h('p', { class: 'meta' }, 'Nothing happened in ' + listed(quiet) + '.'))
    if (d.unplaced) out.push(h('p', { class: 'faint' }, plural(d.unplaced, 'missed-note report', 'missed-note reports') + ' named no session the record has.'))
    return out
  }
})()
