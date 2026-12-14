// Wiki lineup for hermes webapp and Hermes Desktop.
// The dashboard tab is not loaded by those shells. Reading the vault stays
// on /api/plugins/signals-wiki. Disk plugins are uncompiled ESM.

import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import { ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'

function messageOf(err) {
  if (!err) return 'request failed'
  if (typeof err === 'string') return err
  return err.message || String(err)
}

function WikiPage({ ctx }) {
  const [rail, setRail] = useState(null)
  const [error, setError] = useState('')
  const [page, setPage] = useState(null)
  const [loading, setLoading] = useState('')

  useEffect(() => {
    let cancelled = false
    ctx.rest('/rail').then(data => {
      if (!cancelled) {
        setRail(data)
        setError('')
      }
    }).catch(err => {
      if (!cancelled) setError(messageOf(err))
    })
    return () => { cancelled = true }
  }, [])

  async function openPage(path) {
    if (!path) return
    setLoading(path)
    try {
      const data = await ctx.rest(`/page?path=${encodeURIComponent(path)}`)
      setPage(data)
      setError('')
    } catch (err) {
      setError(messageOf(err))
    } finally {
      setLoading('')
    }
  }

  const sections = (rail && rail.sections) || []

  return jsxs('div', {
    className: 'flex h-full min-h-0 gap-4 overflow-hidden p-4 text-sm',
    children: [
      jsxs('aside', {
        className: 'w-64 shrink-0 overflow-auto',
        children: [
          jsx('h1', { className: 'mb-3 text-base font-medium', children: 'Wiki' }),
          error ? jsx('p', { className: 'mb-2 text-(--ui-text-tertiary)', children: error }) : null,
          sections.map(section => jsxs('section', {
            className: 'mb-4',
            children: [
              jsx('h2', { className: 'mb-1 font-medium', children: section.label || section.id }),
              jsx('ul', {
                children: (section.recent || []).map(entry => jsx('li', {
                  children: jsx('button', {
                    type: 'button',
                    className: 'w-full truncate text-left hover:underline disabled:opacity-40',
                    disabled: entry.kind === 'dir' || loading === (entry.vault_path || entry.path),
                    onClick: () => openPage(entry.vault_path || entry.path),
                    children: entry.name
                  })
                }, entry.vault_path || entry.path))
              })
            ]
          }, section.id))
        ]
      }),
      jsxs('article', {
        className: 'min-w-0 flex-1 overflow-auto',
        children: page
          ? [
            jsx('h2', { className: 'mb-2 text-base font-medium', children: page.title || page.path }, 'title'),
            jsx('p', { className: 'mb-3 text-(--ui-text-tertiary)', children: page.path }, 'path'),
            (page.links || []).length
              ? jsx('div', {
                className: 'mb-3 flex flex-wrap gap-2',
                children: page.links.filter(link => link.path).map(link => jsx('button', {
                  type: 'button',
                  className: 'rounded border border-(--ui-border) px-2 py-0.5',
                  onClick: () => openPage(link.path),
                  children: link.target || link.path
                }, link.path))
              }, 'links')
              : null,
            jsx('pre', {
              className: 'whitespace-pre-wrap font-sans',
              children: page.text || ''
            }, 'text')
          ]
          : jsx('p', {
            className: 'text-(--ui-text-tertiary)',
            children: 'Pick a note. The vault on disk is unchanged; this page only reads it.'
          })
      })
    ]
  })
}

export default {
  id: 'signals-wiki',
  name: 'Wiki',
  description: 'Hermes wiki vault as a lineup of notes.',
  register(ctx) {
    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        title: 'Wiki',
        data: { path: '/wiki' },
        render: () => jsx(WikiPage, { ctx })
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        data: { path: '/wiki', label: 'Wiki', codicon: 'book' }
      }
    ])
  }
}
