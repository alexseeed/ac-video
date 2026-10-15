import { createHmac, timingSafeEqual } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { escapeHtml as h, interpolate, safeHttpUrl, type Campaign } from './model.js';

const botWords = readFileSync(new URL('./bot-user-agents.txt', import.meta.url), 'utf8').trim().split(/\r?\n/).map(s => s.toLowerCase());
export const isBot = (ua: string) => !ua || botWords.some(word => ua.toLowerCase().includes(word));
export function secureEqual(a: string, b: string): boolean {
  const digest = (s: string) => createHmac('sha256', 'ac-video-auth-compare').update(s).digest();
  return timingSafeEqual(digest(a), digest(b));
}
export function sign(value: string, secret: string): string { return createHmac('sha256', secret).update(value).digest('base64url'); }
export function cookies(header = ''): Record<string, string> {
  return Object.fromEntries(header.split(';').map(p => p.trim().split(/=(.*)/s).slice(0, 2)).filter(p => p.length === 2));
}
export function statusPage(message: string): string {
  return `<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>${h(message)}</title><main style="font:1.2rem system-ui;max-width:50rem;margin:15vh auto;padding:2rem"><h1>${h(message)}</h1><p>Bitte versuche es später erneut.</p></main></html>`;
}
export function landingPage(campaign: Campaign, video: any, beacon: string, internal: boolean): string {
  const vars = video.variables;
  const l = campaign.landing;
  const title = interpolate(l.title || video.title || campaign.name, vars);
  const text = interpolate(l.text, vars);
  const link = (value: string | null | undefined) => { const url = interpolate(value ?? '', vars); return safeHttpUrl(url) ? url : ''; };
  const ctaUrl = link(l.ctaUrl), logoUrl = link(l.logoUrl), calendlyUrl = link(l.calendlyEmbedUrl), imprintUrl = link(l.imprintUrl), privacyUrl = link(l.privacyUrl);
  const playback = encodeURIComponent(video.playbackId);
  const tracking = internal ? '' : `<script nonce="BEACON_NONCE">(() => {
const shortId=${JSON.stringify(video.shortId)}, token=${JSON.stringify(beacon)};
function send(type,progress){navigator.sendBeacon('/e',new Blob([JSON.stringify({shortId,token,type,progress})],{type:'application/json'}));}
send('VIEWED');
const player=document.querySelector('mux-player');let finished=false;
player.addEventListener('play',()=>send('STARTED'));
player.addEventListener('timeupdate',()=>{if(!finished&&Number.isFinite(player.duration)&&player.duration>0&&player.currentTime/player.duration>=.95){finished=true;send('FINISHED',player.currentTime/player.duration);}});
})();</script>`;
  return `<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>${h(title)}</title>
<script defer src="https://cdn.jsdelivr.net/npm/@mux/mux-player@3.6.2/dist/mux-player.js"></script>
<style nonce="BEACON_NONCE">*{box-sizing:border-box}body{margin:0;background:#f5f6f8;color:#111827;font-family:system-ui,sans-serif;line-height:1.6}main{max-width:1000px;margin:32px auto;padding:24px}h1{font-size:clamp(1.5rem,4vw,2.4rem);line-height:1.25;overflow-wrap:anywhere}.logo{max-width:180px;max-height:70px}mux-player{display:block;aspect-ratio:16/9;width:100%;background:#111;border-radius:12px;overflow:hidden}.text{white-space:pre-wrap;overflow-wrap:anywhere}.cta{display:inline-block;margin:20px 0;padding:14px 22px;border:2px solid ${h(l.brandColor)};border-radius:8px;background:white;color:${h(l.brandColor)};font-weight:700;text-decoration:underline}.cta:focus-visible,a:focus-visible{outline:3px solid #2563eb;outline-offset:5px}footer{display:flex;gap:24px;flex-wrap:wrap;margin-top:32px}footer a{color:#26364b}iframe{width:100%;height:700px;border:0}.internal{font-size:.9rem}@media(max-width:500px){main{margin:8px auto;padding:16px}footer{gap:18px}iframe{height:650px}}</style></head>
<body><main>${logoUrl ? `<img class="logo" src="${h(logoUrl)}" alt="${h(campaign.name)}">` : ''}<h1>${h(title)}</h1>
${internal ? '<p class="internal" role="status">Interne Vorschau · Tracking deaktiviert</p>' : ''}
<mux-player playback-id="${h(video.playbackId)}" poster="https://image.mux.com/${playback}/thumbnail.jpg?time=0&amp;width=600" stream-type="on-demand" metadata-video-title="${h(title)}" aria-label="${h(title)}" accent-color="${h(l.brandColor)}"></mux-player>
${text ? `<p class="text">${h(text)}</p>` : ''}
${ctaUrl && l.ctaLabel ? `<a class="cta" href="${h(ctaUrl)}" rel="noopener noreferrer">${h(interpolate(l.ctaLabel, vars))}</a>` : ''}
${calendlyUrl ? `<section aria-label="Termin buchen"><iframe title="Termin über Calendly buchen" src="${h(calendlyUrl)}" loading="lazy"></iframe><p><a href="${h(calendlyUrl)}">Kalender in einem eigenen Fenster öffnen</a></p></section>` : ''}
<footer>${imprintUrl ? `<a href="${h(imprintUrl)}">Impressum</a>` : ''}${privacyUrl ? `<a href="${h(privacyUrl)}">Datenschutz</a>` : ''}</footer></main>${tracking}</body></html>`;
}
