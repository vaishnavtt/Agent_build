/** Standalone browser test. The loopback server supplies synthetic history records. */
import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { promisify } from 'node:util';
import { createServer } from 'vite';

const upstream = new AbortController();
let fixture, fixturePort, server, profile, chrome, ws, browserSocket, closeBrowser;
let testError;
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
      try {
        const reply = await fetch('http://127.0.0.1:' + fixturePort + url.pathname + url.search,
          { headers: { cookie: req.headers.cookie ?? '' }, signal: upstream.signal });
        res.statusCode = reply.status;
        res.setHeader('Content-Type', 'application/json');
        res.end(await reply.text());
      } catch (error) {
        if (!upstream.signal.aborted) return next(error);
        res.destroy();
      }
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

async function until(read, label) {
  for (let i=0; i<150; i++) {
    try { const value=await read(); if(value) return value; } catch { /* starting */ }
    await delay(100);
  }
  throw Error('Timed out waiting for ' + label);
}
function within(promise, label, ms = 5000) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(Error('Timed out waiting for ' + label)), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

async function stopChild(child, label, tree = false) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, 'exit');
  if (tree && process.platform === 'win32') {
    try {
      await promisify(execFile)(path.join(process.env.SystemRoot || 'C:/Windows', 'System32', 'taskkill.exe'),
        ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true, timeout: 8000 });
    } catch (error) {
      // Chrome can exit while taskkill is enumerating its process tree.
      await within(exited, label + ' exit after taskkill', 20000).catch(() => { throw error; });
    }
  } else {
    child.kill(tree ? 'SIGKILL' : 'SIGTERM');
  }
  await within(exited, label + ' exit', 20000);
}

try {
  fixture = spawn(process.env.MEMBER6_PYTHON || path.resolve('../backend/.venv/Scripts/python.exe'),
    ['-B', '-m', 'tests.repair_history_browser_fixture'], { cwd: '../backend', windowsHide: true,
      env: { ...process.env, DATABASE_URL: 'sqlite:///:memory:' }, stdio: ['ignore', 'pipe', 'inherit'] });
  fixturePort = await within(new Promise((resolve, reject) => {
    fixture.once('error', reject);
    fixture.once('exit', code => reject(Error('Fixture exited: ' + code)));
    fixture.stdout.once('data', data => resolve(Number(data.toString().trim())));
  }), 'Python fixture startup', 45000);
  assert(Number.isInteger(fixturePort) && fixturePort > 0);
  server = await createServer({ plugins: [plugin], server: { host: '127.0.0.1', port: 0 } });
  await server.listen();

  profile = await mkdtemp(path.join(tmpdir(), 'repair-history-'));
  chrome = spawn(process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
    ['--headless=new','--disable-gpu','--disable-background-networking','--no-first-run','--remote-debugging-port=0',
      '--user-data-dir='+profile,'about:blank'], { stdio:'ignore', windowsHide:true });
  await within(once(chrome, 'spawn'), 'Chrome startup');
  const port = await until(async () => (await readFile(path.join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0], 'Chrome');
  const getDebugInfo = async (endpoint) =>
    (await fetch('http://127.0.0.1:' + port + endpoint, {
      headers: { connection: 'close' }, signal: AbortSignal.timeout(10000),
    })).json();
  const [tab] = await getDebugInfo('/json/list');
  const debuggerInfo = await getDebugInfo('/json/version');
  ws = new WebSocket(tab.webSocketDebuggerUrl);
  await within(once(ws, 'open'), 'page DevTools connection', 10000);

  let sequence = 0;
  const replies = new Map();
  const pageClosed = once(ws, 'close');
  ws.addEventListener('close', () => {
    for (const reply of replies.values()) reply.reject(Error('DevTools connection closed'));
    replies.clear();
  });
  ws.addEventListener('message', event => {
    const msg = JSON.parse(event.data);
    const reply = replies.get(msg.id);
    if (reply) {
      if (msg.error) reply.reject(Error(msg.error.message));
      else reply.resolve(msg.result);
    }
  });
  const send = (method, params) => {
    const id = ++sequence;
    return within(new Promise((resolve, reject) => {
      replies.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    }), method, 20000).finally(() => replies.delete(id));
  };
  closeBrowser = async () => {
    if (ws.readyState === WebSocket.OPEN) ws.close();
    if (chrome.exitCode !== null || chrome.signalCode !== null) {
      await within(pageClosed, 'page DevTools closure', 10000);
      return;
    }

    const exited = once(chrome, 'exit');
    browserSocket = new WebSocket(debuggerInfo.webSocketDebuggerUrl);
    await within(once(browserSocket, 'open'), 'browser DevTools connection', 10000);
    const browserClosed = once(browserSocket, 'close');
    // Browser.close ends every target owned by this disposable browser profile.
    browserSocket.send(JSON.stringify({ id: 1, method: 'Browser.close' }));
    await within(Promise.all([pageClosed, browserClosed, exited]), 'Chrome and DevTools shutdown', 20000);
  };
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
} catch (error) {
  testError = error;
} finally {
  upstream.abort();
  const tasks = [
    (async () => {
      try {
        await closeBrowser?.();
      } catch {
        // On Windows the Chrome launcher can outlive its DevTools endpoint.
        // Escalate only the still-running process tree created by this fixture.
        await stopChild(chrome, 'Chrome', true);
      } finally {
        for (const socket of [ws, browserSocket]) {
          if (socket && socket.readyState < WebSocket.CLOSING) socket.close();
        }
        await stopChild(chrome, 'Chrome', true);
      }
      if (profile) {
        const resolvedProfile = path.resolve(profile);
        assert.equal(path.dirname(resolvedProfile), path.resolve(tmpdir()));
        assert(path.basename(resolvedProfile).startsWith('repair-history-'));
        await rm(resolvedProfile, { recursive: true, force: true, maxRetries: 5 });
      }
    })(),
    stopChild(fixture, 'Python fixture'),
    within(server?.close(), 'Vite shutdown'),
  ];
  const failures = (await Promise.allSettled(tasks))
    .filter(result => result.status === 'rejected').map(result => result.reason);
  if (failures.length) throw new AggregateError(failures, 'Browser fixture cleanup failed', { cause: testError });
}
if (testError) throw testError;
console.log('Chrome fixture passed all Repair Panel assertions and clean shutdown.');
