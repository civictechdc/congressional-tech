import assert from 'node:assert/strict';

async function checkTargets(locator) {
  const sizes = await locator.evaluateAll(nodes => nodes.map(node => {
    const {width, height} = node.getBoundingClientRect();
    return [width, height];
  }));
  assert.ok(sizes.length && sizes.every(([w, h]) => w >= 44 && h >= 44),
    `${locator} needs 44px targets, got ${JSON.stringify(sizes)}`);
}

// Include alpha when comparing the border with the white select surface.
function contrastOnWhite(color) {
  const [r, g, b, alpha = 1] = color.match(/[\d.]+/g).map(Number);
  const linear = channel => {
    const c = channel / 255 * alpha + (1 - alpha);
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 1.05 / (0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b) + 0.05);
}

async function openTable(section, caption) {
  const summary = section.locator('summary');
  assert.equal(await summary.count(), 1);
  assert.equal(await summary.innerText(), 'View as table');
  await checkTargets(summary);
  assert.equal(await section.getByRole('table').count(), 0);
  await summary.press('Enter');
  await summary.page().keyboard.press('Tab');
  const region = section.getByRole('region', {name: caption, exact: true});
  assert.equal(await region.count(), 1);
  assert.ok(await region.evaluate(node => node === document.activeElement && node.tabIndex === 0));
  const table = region.getByRole('table', {name: caption, exact: true});
  assert.equal(await table.count(), 1);
  assert.equal(await table.locator('caption').innerText(), caption);
  return table;
}

async function checkRanking(section, table, uploads) {
  const headers = await table.getByRole('columnheader').allTextContents();
  assert.deepEqual(headers, uploads
    ? ['Committee', 'Total videos', 'Has Event ID', 'Missing Event ID']
    : ['Committee', 'Full hearings']);
  const chart = await section.locator('.dash-board-row').evaluateAll(rows => rows.map(row => [
    row.querySelector('.dash-board-name').innerText,
    row.querySelector('.dash-board-value').firstChild.textContent,
    ...Array.from(row.querySelectorAll('.dash-board-seg[title]'), segment => segment.title),
  ]));
  assert.ok(chart.length);
  const data = await table.locator('tbody tr').evaluateAll(rows =>
    rows.map(row => Array.from(row.cells, cell => cell.innerText)));
  assert.ok(data.every(row => row.length === headers.length));
  assert.equal(await table.getByRole('rowheader').count(), chart.length);
  assert.deepEqual(data.map(([name, total, tagged, missing]) => [
    name, total,
    ...(uploads && tagged !== '0' ? [`Has Event ID: ${tagged}`] : []),
    ...(uploads && missing !== '0' ? [`Missing Event ID: ${missing}`] : []),
  ]), chart);
}

// Exercise the built island, including the scale applied by the SVG viewport.
export async function checkCoverageDashboard(page) {
  const filters = page.locator('.dash-filter select');
  await checkTargets(filters);
  const borders = await filters.evaluateAll(nodes => nodes.map(node => {
    const style = getComputedStyle(node);
    return [parseFloat(style.borderTopWidth), style.borderTopColor];
  }));
  for (const [width, color] of borders) {
    assert.ok(width > 0 && contrastOnWhite(color) >= 3, `Filter border ${color} needs 3:1 contrast`);
  }
  const board = page.getByRole('region', {name: 'Committee leaderboard', exact: true});
  await checkTargets(board.getByRole('link'));
  const columns = page.getByRole('region', {name: 'Coverage by congress and party control'});
  const congressTable = await openTable(columns, 'Event ID coverage by Congress');
  const controls = await congressTable.locator('tbody td:first-of-type').allTextContents();
  assert.ok(controls.some(text => text.includes('No party control (joint)')));
  assert.ok(controls.every(text => !/Joint: (Democratic|Republican)/.test(text)));
  const table = await openTable(board, 'Full hearing recordings by committee');
  await checkRanking(board, table, false);

  await board.getByRole('button', {name: 'All channel videos'}).click();
  const uploads = board.getByRole('table', {name: 'Channel videos by committee'});
  await checkRanking(board, uploads, true);
  await checkTargets(board.getByRole('link'));
  for (const [selector, paint] of [
    ['.dash-donut circle:last-of-type', 'stroke'],
    ['.dash-columns rect[rx]', 'fill'],
    ['.dash-board-seg[title^="Missing Event ID"]', 'backgroundColor'],
    ['.dash-legend li:last-child .dash-swatch', 'backgroundColor'],
  ]) {
    const colors = await page.locator(selector).evaluateAll((nodes, key) =>
      nodes.map(node => getComputedStyle(node)[key]), paint);
    assert.deepEqual([...new Set(colors)], ['rgb(161, 98, 7)'], `${selector} needs 4.92:1 ochre on white`);
  }

  await page.setViewportSize({width: 320, height: 768});
  for (const selector of ['.dash-axis-text', '.dash-axis-sub']) {
    const sizes = await columns.locator(selector).evaluateAll(nodes =>
      nodes.map(node => parseFloat(getComputedStyle(node).fontSize) * node.getScreenCTM().d));
    assert.ok(sizes.length && Math.min(...sizes) >= 12, `${selector} rendered below 12px`);
  }
  for (const scroll of [columns.locator('.dash-plot'), congressTable.locator('..'), uploads.locator('..')]) {
    if (await scroll.evaluate(node => node.scrollWidth > node.clientWidth)) {
      assert.equal(await scroll.evaluate(node => node.tabIndex), 0);
      await scroll.press('ArrowRight');
      await page.waitForFunction(node => node.scrollLeft > 0, await scroll.elementHandle());
    }
  }
  await checkTargets(filters);
  await checkTargets(page.locator('.dash-table-details summary'));
  await checkTargets(board.getByRole('link'));
  await filters.nth(0).selectOption('119');
  await checkRanking(board, uploads, true);
  await filters.nth(1).selectOption('house');
  // Exercise the empty state with a combination the form ordinarily disables.
  await filters.nth(2).selectOption('Democratic', {force: true});
  const reset = page.getByRole('button', {name: 'Reset filters'});
  await checkTargets(reset);
  await reset.click();
  await board.waitFor();
}
