async (page) => {
  page.setDefaultTimeout(3500)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const errors = [],
    checks = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.reload()
  const el = (id) => page.locator('#' + id),
    click = (id) => el(id).click({ timeout: 3500 })
  async function drag(id = 'wave', from = 0.18, to = 0.37) {
    const node = el(id)
    await node.evaluate((e) => e.scrollIntoView({ block: 'center', behavior: 'instant' }))
    const { x, y, width, height } = await node.boundingBox(),
      k = id === 'roll' ? 43 : 0
    const at = (v) => x + k + (width - k) * v
    await page.mouse.move(at(from), y + height * 0.5)
    await page.mouse.down()
    await page.mouse.move(at(to), y + height * 0.5, { steps: 7 })
    await page.mouse.up()
  }
  async function song(i) {
    await page.locator('.song').nth(i).click({ timeout: 4000 })
    await page.waitForFunction(
      (i) =>
        document.querySelector('#fileName').textContent ===
          ['測試鋼琴', '測試預覽', '測試匯入', '測試改編', '測試裁切'][i] &&
        !document.querySelector('#promptOpen').hidden,
      i,
      { timeout: 5000 },
    )
  }
  const verify = (cond, s) => {
    if (!cond) throw Error(s)
    checks.push(s)
  }
  const val = () => el('promptText').inputValue()
  const count = () => page.locator('.prompt-range').count()
  const manual = async (a, b) => {
    await el('promptStart').fill(a)
    await el('promptEnd').fill(b)
    await page.locator('#promptBounds button').click()
  }
  const enter = async (i) => {
    await song(i)
    if (await el('repairBar').isVisible()) await click('clearRange')
  }
  await page.waitForSelector('#promptOpen')
  verify(await el('versionNotice').isHidden(), 'matching server')
  for (const i of [0, 1, 2, 3, 4]) {
    await enter(i)
    await click('promptOpen')
    verify((await el('promptDone').isDisabled()) && !(await val()), 'empty ' + i)
    await drag('wave')
    const first = await val()
    verify((await count()) === 1 && first.includes('1. 0:') && first.includes('編修版本：0'), 'auto ' + i)
    await click('promptDone')
    if (i === 1) verify(first.includes('來源 1:') && first.includes('試聽片段'), 'preview offset')
    if (i === 2) verify(first.includes('尚未綁定原音') && first.includes('匯入的 MIDI 原檔'), 'unbound')
    if (i === 4) verify(first.includes('裁切或分段'), 'segment')
    await click('promptClose')
    await drag()
    verify(await el('promptFromRange').isVisible(), 'shortcut ' + i)
    await click(i % 2 ? 'promptFromRange' : 'promptOpen')
    verify((await val()) === first && !(await el('promptCapture').isVisible()), 'same prompt ' + i)
    const old = await el('rangeStart').inputValue()
    await drag('roll', 0.83, 0.6)
    verify((await count()) === 2 && (await el('rangeStart').inputValue()) === old, 'reverse roll ' + i)
    await click('promptCancel')
    verify(
      (await count()) === 0 && !(await val()) && (await el('rangeStart').inputValue()) === old,
      'regular retained ' + i,
    )
    await click('clearRange')
  }
  await enter(0)
  await click('promptOpen')
  await click('promptTypeTime')
  await manual('0:25.208', '0:14.096')
  verify((await count()) === 0 && (await el('promptNotice').isVisible()), 'bad range')
  await manual('14.096', '25.208')
  await page.getByLabel('音高或調性不對', { exact: true }).check()
  await page.getByLabel('自訂問題', { exact: true }).check()
  await page.locator('.prompt-custom textarea').fill('檢查高音')
  await el('promptNotes').fill('保留伴奏')
  await manual('14.096', '25.208')
  verify((await count()) === 1 && (await el('promptNotice').textContent()).includes('已經加入'), 'duplicate')
  await manual('0:03', '0:06.125')
  const t = await val()
  verify(
    t.includes('1. 0:03–0:06.125') &&
      t.includes('2. 0:14.096–0:25.208') &&
      t.indexOf('音高或調性') > t.indexOf('2. 0:14') &&
      t.includes('檢查高音') &&
      t.includes('保留伴奏'),
    'sort + text',
  )
  await click('promptMore')
  await drag('wave', 0.4, 0.32)
  await click('promptDone')
  verify((await count()) === 3 && (await val()).includes('檢查高音'), 'more')
  await page.getByRole('button', { name: '移除第 2 段' }).click()
  verify((await val()) === t, 'delete only 2')
  await page.evaluate(() =>
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: async (s) => (window.testCopy = s) },
    }),
  )
  await el('promptStart').fill('0:01')
  await click('promptCopy')
  verify(
    (await el('promptNotice').textContent()).includes('尚未加入') &&
      !(await page.evaluate(() => window.testCopy)),
    'unfinished manual range',
  )
  await el('promptStart').fill('')
  await click('promptCopy')
  verify((await page.evaluate(() => window.testCopy)) === t, 'clipboard')
  await page.evaluate(() =>
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: async () => {
          throw Error('denied')
        },
      },
    }),
  )
  await click('promptCopy')
  verify(
    await el('promptText').evaluate((e) => e.selectionStart === 0 && e.selectionEnd === e.value.length),
    'fallback',
  )
  for (let i = 0; i < 2; i++) await page.getByRole('button', { name: '移除第 1 段' }).click()
  verify(
    (await count()) === 0 && !(await val()) && (await el('promptDone').isDisabled()),
    'empty after delete',
  )
  await drag()
  await song(2)
  await click('promptOpen')
  verify((await count()) === 0 && !(await val()) && !(await el('promptNotes').inputValue()), 'switch')
  await click('promptCancel')
  await song(0)
  await el('wave').click({ position: { x: 87, y: 21 } })
  verify(!(await el('repairBar').isVisible()), 'click seek')
  await page.locator('#advancedEdit summary').click()
  await el('rangeStart').fill('0.02')
  await el('rangeEnd').fill('0.03')
  verify(await el('keepSelected').isVisible(), 'crop allows exactly 10 ms')
  await el('rangeEnd').fill('0.029')
  verify(await el('keepSelected').isHidden(), 'crop rejects 9 ms')
  await click('clearRange')
  await page.locator('#advancedEdit summary').click()
  verify(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'width')
  verify(!errors.length, errors.join(', '))
  return { passed: checks.length, errors }
}
