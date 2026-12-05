const API_ROOT = 'api/v1/financial-statements';
let indexData = null;
let cfMode = 'current';

const $ = (selector) => document.querySelector(selector);
const fmtSigned = (value, explicitPlus = false) => {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—';
  const n = Number(value);
  const abs = Math.abs(n).toLocaleString('en-US');
  return n < 0 ? `-${abs}` : (n > 0 && explicitPlus ? `+${abs}` : abs);
};

function readTokens() {
  const style = getComputedStyle(document.documentElement);
  const get = (name) => style.getPropertyValue(name).trim();
  return {
    surface: get('--k-color-surface'), foreground: get('--k-color-foreground'),
    muted: get('--k-color-muted-foreground'), border: get('--k-color-border'),
    primary: get('--k-color-primary'), success: get('--k-color-success'),
    warning: get('--k-color-warning'), danger: get('--k-color-danger'),
    fontMono: get('--k-font-family-mono'), fontSans: get('--k-font-family-sans'),
  };
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined) continue;
    if (key === 'className') node.className = value;
    else if (key === 'text') node.textContent = value;
    else node.setAttribute(key, String(value));
  }
  for (const child of children) {
    if (child !== null && child !== undefined) node.append(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

function setState(state, title, detail, withRetry = false) {
  const box = $('#page-state');
  box.dataset.state = state;
  box.hidden = false;
  box.replaceChildren(el('strong', { text: title }), el('p', { text: detail }));
  if (withRetry) {
    const button = el('button', { className: 'k-button', type: 'button', text: '再試行' });
    button.addEventListener('click', loadIndex);
    box.append(button);
  }
}

function renderSummaryParagraph(item) {
  const paragraph = el('p');
  const text = item.text || '';
  const expression = /\[([^\]]+)\]\(([^)\s]+)\)/g;
  const linkMap = new Map((item.links || []).map((link) => [link.raw_href || link.url, link.url]));
  let cursor = 0;
  for (const match of text.matchAll(expression)) {
    if (match.index > cursor) paragraph.append(text.slice(cursor, match.index));
    paragraph.append(el('a', { href: linkMap.get(match[2]) || match[2], target: '_blank', rel: 'noreferrer', text: `${match[1]} ↗` }));
    cursor = match.index + match[0].length;
  }
  if (cursor < text.length) paragraph.append(text.slice(cursor));
  return paragraph;
}

function renderSourceLine(targetId, source) {
  const host = document.getElementById(targetId);
  host.replaceChildren(el('span', { text: '出典：' }));
  if (!source?.links?.length) {
    host.append(el('span', { text: source?.label || '未記録' }));
    return;
  }
  source.links.forEach((link, index) => {
    if (index) host.append(document.createTextNode(' · '));
    host.append(el('a', { href: link.url, target: '_blank', rel: 'noreferrer', text: `${link.label} ↗` }));
  });
}

function renderStatementTable(targetId, tableId, statement, unitLabel) {
  const wrap = document.getElementById(targetId);
  wrap.replaceChildren();
  if (!statement) {
    wrap.append(el('div', { className: 'k-notice', 'data-state': 'empty' }, [
      el('strong', { text: '表データなし' }), el('p', { text: '対象ファイルにこの財務諸表が含まれていません。' }),
    ]));
    return;
  }
  const table = el('table', { id: tableId, className: 'k-data-table' });
  table.append(el('caption', { text: `${statement.heading}（${unitLabel || '単位未記載'}）` }));
  table.append(el('thead', {}, [el('tr', {}, [
    el('th', { scope: 'col', text: statement.columns.item }),
    el('th', { scope: 'col', 'data-align': 'numeric', text: statement.columns.current }),
    el('th', { scope: 'col', 'data-align': 'numeric', text: statement.columns.comparison }),
  ])]));
  const body = el('tbody');
  for (const row of statement.rows) {
    body.append(el('tr', { 'data-role': row.role || 'unknown' }, [
      el('th', { scope: 'row', text: row.label }),
      el('td', { className: 'k-num', text: row.current_raw }),
      el('td', { className: 'k-num', text: row.comparison_raw }),
    ]));
  }
  table.append(body);
  wrap.append(table);
}

function purgePlot(cardId) {
  const plot = document.getElementById(`${cardId}-plot`);
  if (plot && window.Plotly) window.Plotly.purge(plot);
}

function plotLayout(tokens, height) {
  return {
    height,
    margin: { l: 76, r: 18, t: 16, b: 100 },
    paper_bgcolor: tokens.surface,
    plot_bgcolor: tokens.surface,
    font: { family: tokens.fontSans, color: tokens.foreground, size: 12 },
    showlegend: false,
    xaxis: { automargin: true, tickfont: { color: tokens.foreground }, showgrid: false, zeroline: false },
    yaxis: {
      automargin: true, tickformat: ',d', tickfont: { family: tokens.fontMono, color: tokens.muted },
      gridcolor: tokens.border, zeroline: true, zerolinecolor: tokens.foreground, zerolinewidth: 1,
    },
  };
}

const plotConfig = { responsive: true, displayModeBar: false, displaylogo: false, staticPlot: true };

function renderFailClosedExhibit(cardId, exhibit, tableId) {
  purgePlot(cardId);
  document.getElementById(cardId).replaceChildren(
    el('figcaption', { className: 'k-chart-header' }, [
      el('h3', { text: exhibit?.title || 'Exhibit' }), el('span', { text: '描画停止 (fail-closed)' }),
    ]),
    el('div', { className: 'k-notice', 'data-state': 'error', role: 'alert' }, [
      el('strong', { text: `図表を生成できません (${exhibit?.error?.code || 'unknown_error'})` }),
      el('p', { text: exhibit?.error?.message || '入力表の検証でエラーが検出されました。表はそのまま表示しています。' }),
    ]),
    el('a', { className: 'k-sub', href: `#${tableId}`, text: '対応する財務諸表へ移動 ↑' }),
  );
}

function exhibitFooter(exhibit, tableId) {
  return el('div', { className: 'k-source-line' }, [
    el('a', { href: `#${tableId}`, text: '対応表を見る' }),
    exhibit.source?.url
      ? el('a', { href: exhibit.source.url, target: '_blank', rel: 'noreferrer', text: `出典：${exhibit.source.label} ↗` })
      : el('span', { text: '出典：未記録' }),
  ]);
}

function renderPlotOrFail(cardId, exhibit, tableId, plot, traces, layout) {
  try {
    if (!window.Plotly) throw new Error('Plotly bundle is unavailable.');
    window.Plotly.newPlot(plot, traces, layout, plotConfig).catch((error) => {
      renderFailClosedExhibit(cardId, { ...exhibit, error: { code: 'plot_render_error', message: error.message } }, tableId);
    });
  } catch (error) {
    renderFailClosedExhibit(cardId, { ...exhibit, error: { code: 'plot_render_error', message: error.message } }, tableId);
  }
}

function renderWaterfallExhibit(cardId, exhibit, mode, tableId) {
  purgePlot(cardId);
  if (!exhibit || exhibit.status !== 'ok') return renderFailClosedExhibit(cardId, exhibit, tableId);
  const bridge = exhibit.number === 3 ? exhibit[mode] : exhibit;
  const tokens = readTokens();
  const plot = el('div', {
    id: `${cardId}-plot`, className: 'k-chart-canvas-wrap', role: 'img',
    'aria-label': `${exhibit.title} (${bridge.period || exhibit.current_period})`,
  });
  const card = document.getElementById(cardId);
  card.replaceChildren(el('figcaption', { className: 'k-chart-header' }, [
    el('h3', { text: exhibit.title }),
    el('span', { text: `${exhibit.unit || ''}${bridge.difference ? ` · Difference ${fmtSigned(bridge.difference, true)}` : ''}` }),
  ]));

  if (exhibit.number === 3) {
    const toggle = el('div', { className: 'k-toolbar', role: 'group', 'aria-label': 'Cash flow 表示期間' });
    for (const [key, label] of [['current', `当期 (${exhibit.current.period})`], ['comparison', `比較期 (${exhibit.comparison.period})`]]) {
      const button = el('button', { type: 'button', className: 'k-button', 'aria-pressed': String(cfMode === key), text: label });
      button.addEventListener('click', () => {
        cfMode = key;
        renderWaterfallExhibit(cardId, exhibit, cfMode, tableId);
      });
      toggle.append(button);
    }
    card.append(toggle);
  }

  const legendRows = [
    ['k-swatch--total', 'Beginning / ending balance'],
    ['k-swatch--positive', 'Increase (+)'],
    ['k-swatch--negative', 'Decrease (-)'],
    ...(bridge.difference ? [['k-swatch--difference', `Difference (${fmtSigned(bridge.difference, true)})`]] : []),
  ];
  card.append(
    el('div', { className: 'k-chart-legend' }, legendRows.map(([cls, label]) => el('span', { className: 'k-legend-item' }, [el('span', { className: `k-swatch ${cls}` }), label]))),
    plot,
    exhibitFooter(exhibit, tableId),
  );

  const bars = bridge.bars;
  const trace = {
    type: 'waterfall',
    x: bars.map((bar) => bar.short_label),
    y: bars.map((bar) => bar.delta),
    measure: bars.map((bar) => bar.kind === 'total' ? 'total' : 'relative'),
    text: bars.map((bar) => fmtSigned(bar.delta, bar.delta > 0)),
    textposition: 'outside',
    connector: { line: { color: tokens.muted, width: 1 } },
    increasing: { marker: { color: tokens.success } },
    decreasing: { marker: { color: tokens.danger } },
    totals: { marker: { color: tokens.foreground } },
    hovertemplate: '%{x}<br>%{text} ' + (exhibit.unit || '') + '<extra></extra>',
  };
  const layout = plotLayout(tokens, 360);
  layout.height = plot.clientHeight || layout.height;
  layout.yaxis.title = { text: exhibit.unit || '', font: { size: 11, color: tokens.muted } };
  renderPlotOrFail(cardId, exhibit, tableId, plot, [trace], layout);
}

function renderBalanceSheetExhibit(cardId, exhibit, tableId) {
  purgePlot(cardId);
  if (!exhibit || exhibit.status !== 'ok') return renderFailClosedExhibit(cardId, exhibit, tableId);
  const tokens = readTokens();
  const periods = exhibit.periods;
  const plot = el('div', {
    id: `${cardId}-plot`, className: 'k-chart-canvas-wrap k-chart-canvas-wrap--tall', role: 'img',
    'aria-label': `${exhibit.title}: assets, positive and negative claims stack, and signed total claims`,
  });
  const differences = periods.filter((period) => period.difference !== 0)
    .map((period) => `${period.period}: ${fmtSigned(period.difference, true)}`).join(' · ');
  const legendRows = [
    ['k-swatch--total', 'Assets'], ['k-swatch--positive', 'Liabilities'], ['k-swatch--mezzanine', 'Mezzanine'],
    ['k-swatch--negative', 'Equity / deficit'], ['k-swatch--signed-total', 'Signed total claims'],
    ...(exhibit.has_nonzero_difference ? [['k-swatch--warning', 'Difference']] : []),
  ];
  document.getElementById(cardId).replaceChildren(
    el('figcaption', { className: 'k-chart-header' }, [
      el('h3', { text: exhibit.title }),
      el('span', { text: `${exhibit.unit || ''}${differences ? ` · Difference ${differences}` : ''}` }),
    ]),
    el('p', { className: 'k-sub', text: '資産合計・負債等の正負別積み上げ・負債等の符号付き合計を別々の棒で表示します。ゼロ線より下は負の資本を示します。' }),
    el('div', { className: 'k-chart-legend' }, legendRows.map(([cls, label]) => el('span', { className: 'k-legend-item' }, [el('span', { className: `k-swatch ${cls}` }), label]))),
    plot,
    exhibitFooter(exhibit, tableId),
  );

  const xAssets = periods.map((period) => `${period.period}\nAssets`);
  const xClaims = periods.map((period) => `${period.period}\nClaims stack`);
  const xSigned = periods.map((period) => `${period.period}\nSigned total`);
  const traces = [{
    type: 'bar', name: 'Assets', x: xAssets, y: periods.map((period) => period.assets), base: 0,
    marker: { color: tokens.foreground }, text: periods.map((period) => fmtSigned(period.assets)), textposition: 'outside',
    hovertemplate: 'Assets: %{text} ' + (exhibit.unit || '') + '<extra></extra>',
  }];
  const roles = [
    ['liabilities', 'Liabilities', tokens.success], ['mezzanine', 'Mezzanine', tokens.primary],
    ['equity', 'Equity / deficit', tokens.danger], ['difference', 'Difference', tokens.warning],
  ];
  for (const [role, name, color] of roles) {
    const segments = periods.map((period) => period.segments.find((segment) => segment.role === role) || null);
    if (!segments.some(Boolean)) continue;
    traces.push({
      type: 'bar', name, x: xClaims,
      y: segments.map((segment) => segment ? segment.end - segment.start : null),
      base: segments.map((segment) => segment ? segment.start : 0),
      marker: { color }, customdata: segments.map((segment) => segment ? fmtSigned(segment.value, segment.value > 0) : ''),
      hovertemplate: `${name}: %{customdata} ${exhibit.unit || ''}<extra></extra>`,
    });
  }
  traces.push({
    type: 'bar', name: 'Signed total claims', x: xSigned,
    y: periods.map((period) => period.signed_total_claims), base: 0, width: 0.5,
    marker: { color: tokens.warning, line: { color: tokens.foreground, width: 1 } },
    text: periods.map((period) => fmtSigned(period.signed_total_claims, period.signed_total_claims > 0)), textposition: 'outside',
    hovertemplate: 'Signed total claims: %{text} ' + (exhibit.unit || '') + '<extra></extra>',
  });
  const layout = plotLayout(tokens, 390);
  layout.height = plot.clientHeight || layout.height;
  layout.barmode = 'overlay';
  layout.yaxis.title = { text: exhibit.unit || '', font: { size: 11, color: tokens.muted } };
  renderPlotOrFail(cardId, exhibit, tableId, plot, traces, layout);
}

function renderDocument(doc) {
  cfMode = 'current';
  const meta = doc.metadata || {};
  const pl = doc.statements?.PL;
  const bs = doc.statements?.BS;
  const cf = doc.statements?.CF;
  $('#page-state').hidden = true;
  for (const id of ['meta-section', 'section-pl', 'section-bs', 'section-cf']) document.getElementById(id).hidden = false;

  $('#doc-meta').replaceChildren(
    el('strong', { text: meta.company || doc.title }), el('span', { className: 'k-meta-divider', text: '|' }),
    el('span', { text: meta.period_label || '—' }), el('span', { className: 'k-meta-divider', text: '|' }),
    el('span', { text: meta.consolidation_scope || '—' }), el('span', { className: 'k-meta-divider', text: '|' }),
    el('span', { text: meta.accounting_standard || '—' }), el('span', { className: 'k-meta-divider', text: '|' }),
    el('span', { text: meta.unit_label || meta.unit || '—' }),
    el('span', { className: 'k-badge', 'data-tone': meta.unaudited ? 'warning' : 'success', text: meta.unaudited ? 'UNAUDITED INTERIM' : 'AUDITED' }),
  );

  const revenue = pl?.rows?.find((row) => row.role === 'revenue');
  const subtotal = pl?.rows?.find((row) => row.role === 'subtotal');
  const profit = pl?.rows?.find((row) => row.role === 'profit');
  const closing = cf?.rows?.find((row) => row.role === 'closing');
  const assets = bs?.rows?.find((row) => row.role === 'assets');
  const unit = meta.unit || '';
  const metrics = [
    [revenue?.label || 'Revenue', revenue ? `${fmtSigned(revenue.current)} ${unit}` : '—', revenue ? `比較期 ${fmtSigned(revenue.comparison)} (YoY ${fmtSigned(revenue.current - revenue.comparison, true)})` : '—'],
    [subtotal?.label || 'Operating subtotal', subtotal ? `${fmtSigned(subtotal.current)} ${unit}` : '—', subtotal ? `比較期 ${fmtSigned(subtotal.comparison)} (YoY ${fmtSigned(subtotal.current - subtotal.comparison, true)})` : '—'],
    [profit?.label || 'Net income', profit ? `${fmtSigned(profit.current)} ${unit}` : '—', doc.exhibits?.exhibit1?.status === 'ok' ? `Difference ${fmtSigned(doc.exhibits.exhibit1.difference, true)} ${unit}` : `Exhibit 1: ${doc.exhibits?.exhibit1?.error?.code || 'error'}`],
    [closing?.label || 'Closing cash', closing ? `${fmtSigned(closing.current)} ${unit}` : '—', assets ? `総資産 ${fmtSigned(assets.current)} ${unit}` : '—'],
  ];
  $('#headline-metrics').replaceChildren(...metrics.map(([label, value, note]) => el('article', { className: 'k-card' }, [
    el('div', { className: 'k-label', text: label }), el('div', { className: 'k-value', text: value }), el('div', { className: 'k-sub', text: note }),
  ])));

  const summary = $('#doc-summary');
  summary.hidden = !doc.summary?.length;
  if (doc.summary?.length) summary.replaceChildren(el('div', { className: 'k-label', text: '結論・主要変動要因' }), ...doc.summary.map(renderSummaryParagraph));

  $('#pl-heading').textContent = pl?.heading || '損益計算書（PL）';
  $('#pl-unit').textContent = meta.unit_label || '';
  renderStatementTable('pl-table-wrap', 'table-pl', pl, meta.unit_label || meta.unit);
  renderWaterfallExhibit('exhibit1-card', doc.exhibits?.exhibit1, 'current', 'table-pl');
  renderSourceLine('pl-source', pl?.source);

  $('#bs-heading').textContent = bs?.heading || '貸借対照表（BS）';
  $('#bs-unit').textContent = meta.unit_label || '';
  renderStatementTable('bs-table-wrap', 'table-bs', bs, meta.unit_label || meta.unit);
  renderBalanceSheetExhibit('exhibit2-card', doc.exhibits?.exhibit2, 'table-bs');
  renderSourceLine('bs-source', bs?.source);

  $('#cf-heading').textContent = cf?.heading || 'キャッシュフロー計算書（CF）';
  $('#cf-unit').textContent = meta.unit_label || '';
  renderStatementTable('cf-table-wrap', 'table-cf', cf, meta.unit_label || meta.unit);
  renderWaterfallExhibit('exhibit3-card', doc.exhibits?.exhibit3, cfMode, 'table-cf');
  renderSourceLine('cf-source', cf?.source);
}

function renderSwitcher(documents, selectedId) {
  $('#doc-switcher').replaceChildren(...documents.map((item) => {
    const button = el('button', {
      type: 'button', role: 'tab', className: 'k-button',
      'aria-selected': String(item.id === selectedId), 'aria-pressed': String(item.id === selectedId),
      text: `${item.company} · ${item.period_label} (${item.id})`,
    });
    button.addEventListener('click', () => selectDocument(item.id));
    return button;
  }));
}

async function selectDocument(docId) {
  if (!indexData?.statements?.length) return;
  const target = indexData.statements.find((item) => item.id === docId) || indexData.statements[0];
  renderSwitcher(indexData.statements, target.id);
  const url = new URL(window.location.href);
  url.searchParams.set('doc', target.id);
  window.history.replaceState({}, '', url);
  setState('loading', '読み込み中…', `${target.title} を取得しています。`);
  try {
    const response = await fetch(`${API_ROOT}/${target.path}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    renderDocument(await response.json());
  } catch (error) {
    for (const id of ['meta-section', 'section-pl', 'section-bs', 'section-cf']) document.getElementById(id).hidden = true;
    setState('error', '財務諸表の読み込みに失敗しました', String(error.message || error), true);
  }
}

async function loadIndex() {
  setState('loading', '読み込み中…', '財務諸表インデックスを取得しています。');
  try {
    const response = await fetch(`${API_ROOT}/index.json`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    indexData = await response.json();
    const documents = indexData.statements || [];
    if (!documents.length) {
      $('#doc-switcher').replaceChildren();
      setState('empty', '公開中の財務諸表はありません', 'research/financial-statements/ に fin:role 付きMarkdownが追加されると自動生成されます。');
      return;
    }
    const requested = new URLSearchParams(window.location.search).get('doc');
    await selectDocument(requested || documents[0].id);
  } catch (error) {
    setState('error', 'Canonical financial statements unavailable', String(error.message || error), true);
  }
}

loadIndex();
