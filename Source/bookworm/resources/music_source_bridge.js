// LX custom source adapter. Input and output are one JSON object per process.
'use strict';
const vm = require('node:vm');
const { Buffer } = require('node:buffer');
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => input += chunk);
process.stdin.on('end', async () => {
  try {
    const { script, song, lossless = false } = JSON.parse(input);
    let handler;
    let declared;
    const EVENT_NAMES = { request: 'request', inited: 'inited', updateAlert: 'updateAlert' };
    const request = (url, options, callback) => {
      if (typeof options === 'function') { callback = options; options = {}; }
      options = options || {};
      const job = async () => {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), Math.min(Number(options.timeout) || 10000, 20000));
        try {
          const response = await fetch(url, {
            method: options.method || 'GET',
            headers: options.headers || {},
            body: options.body ?? options.data,
            signal: controller.signal,
            redirect: 'follow',
          });
          const bytes = Buffer.from(await response.arrayBuffer());
          const body = options.responseType === 'arraybuffer' || options.responseType === 'buffer'
            ? bytes : bytes.toString('utf8');
          return { body, statusCode: response.status, headers: Object.fromEntries(response.headers) };
        } finally { clearTimeout(timer); }
      };
      if (callback) { job().then(value => callback(null, value), error => callback(error)); return; }
      return job();
    };
    const lx = {
      EVENT_NAMES, request,
      on: (event, fn) => { if (event === EVENT_NAMES.request) handler = fn; },
      send: (event, value) => { if (event === EVENT_NAMES.inited) declared = value; },
      env: 'desktop', version: '2.12.0',
      utils: { buffer: {
        from: (value, encoding) => Buffer.from(value, encoding),
        bufToString: (value, encoding) => Buffer.from(value).toString(encoding),
      } },
    };
    const quiet = { log() {}, warn() {}, error() {}, group() {}, groupEnd() {}, info() {} };
    const context = vm.createContext({ lx, globalThis: null, console: quiet, Buffer,
      setTimeout, clearTimeout, setInterval, clearInterval, URL, URLSearchParams,
      TextEncoder, TextDecoder, atob, btoa });
    context.globalThis = context;
    vm.runInContext(script, context, { timeout: 3000 });
    await new Promise(resolve => setTimeout(resolve, 150));
    if (!handler || !declared || declared.status === false) throw new Error('音源初始化失败');
    const platform = declared.sources?.wy ? 'wy' : null;
    if (!platform) throw new Error('此音源不支持当前网易云歌曲目录，请切换音源');
    const source = declared.sources[platform];
    if (lossless && !source.qualitys?.includes('flac')) throw new Error('此音源不支持无损 FLAC');
    const quality = lossless ? 'flac' : (source.qualitys?.includes('320k') ? '320k' : (source.qualitys?.[0] || '128k'));
    const musicInfo = { name: song.name, singer: song.singer, id: song.song_id,
      songmid: song.song_id, albumName: song.album, interval: '', source: platform };
    const result = await Promise.race([
      Promise.resolve(handler({ action: 'musicUrl', source: platform, info: { musicInfo, type: quality } })),
      new Promise((_, reject) => setTimeout(() => reject(new Error('音源解析超时')), 24000)),
    ]);
    const url = typeof result === 'string' ? result : result?.url;
    process.stdout.write(JSON.stringify({ url }) + '\n', () => process.exit(0));
  } catch (error) {
    process.stdout.write(JSON.stringify({ error: String(error?.message || error) }) + '\n', () => process.exit(1));
  }
});
