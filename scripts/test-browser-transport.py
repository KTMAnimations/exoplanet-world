"""Real Chrome/WebKit check for bounded synchronous XHR in dedicated workers."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import time
from playwright.async_api import async_playwright


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path == '/slow':
            time.sleep(.2)
        self.send_response(200)
        self.end_headers()
        try:
            self.wfile.write(b'ok')
        except (BrokenPipeError, ConnectionResetError):
            pass


async def run():
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        async with async_playwright() as playwright:
            for name in ('chromium', 'webkit'):
                options = {'headless': True}
                if name == 'chromium' and os.environ.get('EXOPLANET_TEST_CHROMIUM'):
                    options['executable_path'] = os.environ['EXOPLANET_TEST_CHROMIUM']
                browser = await getattr(playwright, name).launch(**options)
                try:
                    page = await browser.new_page()
                    await page.goto(f'http://127.0.0.1:{server.server_port}')
                    result = await page.evaluate('''() => new Promise((resolve, reject) => {
                      const worker = new Worker(URL.createObjectURL(new Blob([`
                        onmessage=({data:origin})=>{
                          const xhr = new XMLHttpRequest(); xhr.open('GET', origin+'/slow', false);
                          xhr.responseType='arraybuffer'; xhr.timeout=25;
                          let error; const start=performance.now();
                          try {xhr.send();} catch(e) {error=e.name;}
                          const next=new XMLHttpRequest();next.open('GET',origin+'/ok',false);next.timeout=1000;next.send();
                          postMessage({error,elapsed:performance.now()-start,status:next.status});
                        };`], {type:'text/javascript'})));
                      const timeout=setTimeout(()=>{worker.terminate();reject(Error('XHR did not time out'));}, 5000);
                      worker.onmessage=({data})=>{clearTimeout(timeout);worker.terminate();resolve(data);};
                      worker.onerror=error=>{clearTimeout(timeout);worker.terminate();reject(Error(error.message));};
                      worker.postMessage(location.origin);
                    })''')
                    assert result['error'] in ('TimeoutError', 'NetworkError'), result
                    assert result['elapsed'] < 1500 and result['status'] == 200, result
                    print(f'PASS {name}: synchronous worker download times out and subsequent requests work: {result}', flush=True)
                finally:
                    await browser.close()
    finally:
        server.shutdown()


asyncio.run(run())
