/** Standalone browser test. The loopback server supplies synthetic history records. */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { createServer } from 'vite';

const fixture = spawn(process.env.MEMBER6_PYTHON || path.resolve('../backend/.venv/Scripts/python.exe'),
  ['-B', '-m', 'tests.repair_history_browser_fixture'], { cwd: '../backend', windowsHide: true,
    env: { ...process.env, DATABASE_URL: 'sqlite:///:memory:' }, stdio: ['ignore', 'pipe', 'inherit'] });
const fixturePort = await new Promise((resolve, reject) => {
  fixture.once('error', reject);
  fixture.once('exit', code => reject(Error('Fixture exited: ' + code)));
  fixture.stdout.once('data', data => resolve(Number(data.toString().trim())));
});
assert(Number.isInteger(fixturePort) && fixturePort > 0);
let reads = 0;
const recovered = [];
const diagnosed = [];
const plugin = {
  name: 'fixture-history', configureServer(server) {
    server.middlewares.use(async (req, res, next) => {
      const url = new URL(req.url, 'http://localhost');
      if (url.pathname === '/fixture') {
        res.setHeader('Set-Cookie', 'fixture_session=reader; HttpOnly; SameSite=Strict; Path=/');
        res.setHeader('Content-Type', 'text/html');
        return res.end(await server.transformIndexHtml('/fixture', '<div id="root"></div><script type="module" src="/@id/virtual:history-test"></script>'));
      }
      if (url.pathname === '/api/v1/repair/readiness') {
        res.setHeader('Content-Type', 'application/json');
        return res.end(JSON.stringify({ diagnosis_available: true, recovery_available: true, blockers: [], dependencies: {} }));
      }
      if (url.pathname === '/api/v1/repair/diagnose') {
        let body = '';
        for await (const chunk of req) body += chunk;
        diagnosed.push(JSON.parse(body));
        await delay(450);
        res.setHeader('Content-Type', 'application/json');
        return res.end(JSON.stringify({ status: 'human_review', explanation: 'Delayed diagnosis for prior selection' }));
      }
      if (url.pathname === '/api/v1/repair/recover') {
        let body = '';
        for await (const chunk of req) body += chunk;
        recovered.push(JSON.parse(body));
        await delay(450);
        res.setHeader('Content-Type', 'application/json');
        return res.end(JSON.stringify({ status: 'human_review', explanation: 'Delayed recovery for prior selection' }));
      }
      if (url.pathname !== '/api/v1/repair/history') return next();
      reads++;
      const reply = await fetch('http://127.0.0.1:' + fixturePort + url.pathname + url.search,
        { headers: { cookie: req.headers.cookie ?? '' } });
      res.statusCode = reply.status;
      res.setHeader('Content-Type', 'application/json');
      res.end(await reply.text());
    });
  },
  resolveId(id) { if (id === 'virtual:history-test') return id; },
  load(id) {
    if (id === 'virtual:history-test') return `
      import React from 'react';
      import {createRoot} from 'react-dom/client';
      import {RepairPanel} from '/src/components/activity/RepairPanel.tsx';
      const root=createRoot(document.querySelector('#root'));
      window.selectRun=(id, active=id, run='demo-run')=>root.render(React.createElement(RepairPanel,{
        failedExecution:{workflow_id:id,workflow_revision_id:'demo-original',execution_run_id:run},
        activeRevision:{workflow_id:active,workflow_revision_id:'demo-original'},
      }));
      window.selectRun('first');`;
  },
};

const server = await createServer({ plugins: [plugin], server: { host: '127.0.0.1', port: 0 } });
let chrome, ws;
async function until(read, label) {
  for (let i=0; i<150; i++) {
    try { const value=await read(); if(value) return value; } catch { /* starting */ }
    await delay(100);
  }
  throw Error('Timed out waiting for ' + label);
}
try {
  await server.listen();
  const profile = await mkdtemp(path.join(tmpdir(), 'repair-history-'));
  chrome = spawn(process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    ['--headless=new','--disable-gpu','--disable-background-networking','--no-first-run','--remote-debugging-port=0',
      '--user-data-dir='+profile,'about:blank'], { stdio:'ignore', windowsHide:true });
  const port = await until(async () => (await readFile(path.join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0], 'Chrome');
  const [tab] = await (await fetch('http://127.0.0.1:'+port+'/json/list')).json();
  ws = new WebSocket(tab.webSocketDebuggerUrl);
  await new Promise(resolve => ws.addEventListener('open', resolve, {once:true}));
  let sequence=0;
  const replies = new Map();
  ws.addEventListener('message', event => {
    const msg=JSON.parse(event.data);
    if (replies.has(msg.id)) { replies.get(msg.id)(msg.result); replies.delete(msg.id); }
  });
  const send=(method,params={})=>new Promise(resolve=>{
    const id=++sequence; replies.set(id,resolve); ws.send(JSON.stringify({id,method,params}));
  });
  const evaluate=async expression=>(await send('Runtime.evaluate',{expression,returnByValue:true})).result.value;
  const visible=async label=>(await evaluate('document.body.innerText')).includes(label);
  await send('Page.navigate',{url:'http://127.0.0.1:'+server.httpServer.address().port+'/fixture'});
  await until(()=>visible('Promotion confirmed'),'verified history');
  const before=reads;
  await send('Page.reload',{ignoreCache:true});
  await until(async()=>reads>before && await visible('recovery-first'),'server reload');
  await evaluate("window.selectRun('slow')");
  await until(()=>visible('Workflow slow'),'slow scope');
  await until(()=>visible('Diagnose failure'),'diagnosis form');
  assert.equal(await evaluate("document.querySelector('input').value"), 'slow');
  assert.equal(await evaluate("document.querySelector('input').readOnly"), true);
  await evaluate("[...document.querySelectorAll('button')].find(b=>b.textContent==='Diagnose failure').click()");
  await until(()=>diagnosed.length===1,'request sent');
  assert.deepEqual(diagnosed[0], {workflow_id:'slow', workflow_revision_id:'demo-original', execution_run_id:'demo-run'});
  await evaluate("window.selectRun('rollback')");
  await until(()=>visible('Rollback confirmed'),'rollback history');
  await delay(650);
  assert(await visible('Regression regression-shape · failed'));
  assert.equal(await visible('recovery-slow'),false);
  assert.equal(await visible('Delayed diagnosis for prior selection'),false);
  assert.equal(await visible('Promotion confirmed'),false);
  await evaluate("window.selectRun('first')");
  await until(()=>visible('Promotion confirmed'),'original workflow history');
  await until(()=>visible('Plan and recover'),'recovery form');
  await evaluate("[...document.querySelectorAll('button')].find(b=>b.textContent==='Plan and recover').click()");
  await until(()=>recovered.length===1,'recovery request sent');
  assert.deepEqual(recovered[0], {workflow_id:'first', workflow_revision_id:'demo-original', execution_run_id:'demo-run'});
  await evaluate("window.selectRun('first', 'rollback')");
  await until(()=>visible('Select an authorized failed run'),'mismatched selection state');
  await delay(650);
  assert.equal(await visible('Delayed recovery for prior selection'),false);
  assert.equal(await visible('Plan and recover'),false);
  assert.equal(await visible('Promotion confirmed'),false);
  await evaluate("window.selectRun('rollback', 'rollback', '')");
  assert.equal(await visible('Plan and recover'),false);
  assert.equal(recovered.length,1);
  await evaluate("window.selectRun('first')");
  await until(()=>visible('Promotion confirmed'),'correctly scoped original history after switching back');
  console.log('Chrome fixture passed: scoped diagnosis, recovery, history, stale responses, missing identity, and confirmed outcomes.');
} finally {
  ws?.close(); chrome?.kill(); fixture.kill(); await server.close();
}
