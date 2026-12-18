// Usage: node tools/shoot.mjs --base=http://localhost:<port> <route> <out.png> [--w=1440] [--h=900] [--reduced] [--full]
//        [--start] [--do=Approve:A-1042,Reject:A-1041,Kill worker,...]
// One screenshot of one route (home, console, proof), optionally after starting the demo and pressing buttons.
import { baseUrl, clickText, flags, freshPage, launch, settle, startDemo, wait } from './lib/browser.mjs';

const f = flags();
const [route = 'home', out = 'shot.png'] = f._;
const browser = await launch();
let code = 0;
try {
  const { page, errors } = await freshPage(browser, { w: Number(f.w ?? 1440), h: Number(f.h ?? 900), reduced: !!f.reduced });
  await page.goto(`${baseUrl(f)}${route === 'home' ? '' : `#/${route}`}`, { waitUntil: 'load' });
  await page.waitForSelector('main');
  await wait(800);
  if (f.start) await startDemo(page);
  for (const step of f.do ? String(f.do).split(',') : []) {
    const [what, id] = step.split(':');
    if (id) {
      const ok = await page.evaluate((what, id) => {
        const b = document.querySelector(`#tag-${id} button[aria-label^="${what} ${id}"]`);
        b?.click();
        return !!b;
      }, what, id);
      if (!ok) throw new Error(`no ${what} button for ${id}`);
    } else if (!(await clickText(page, what))) throw new Error(`no ${what} button`);
    await wait(300);
    await settle(page);
  }
  await wait(Number(f.wait ?? 600));
  await page.screenshot({ path: out, fullPage: !!f.full });
  if (errors.length) {
    console.log(`page errors:\n${errors.join('\n')}`);
    code = 1;
  }
  console.log(`wrote ${out}`);
} finally {
  await browser.close();
}
process.exitCode = code;
