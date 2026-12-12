// WhatsApp bridge for Jarvis, built on Baileys.
//
// Baileys is an unofficial reimplementation of WhatsApp's multi-device
// protocol. It links as a companion device exactly like WhatsApp Web, but it
// is NOT sanctioned by WhatsApp and using it carries a real risk of the number
// being banned. Read SETUP.md before running this.
//
// Listens on 127.0.0.1 only, behind a shared token.

import express from 'express';
import qrcode from 'qrcode-terminal';
import QRCode from 'qrcode';
import { writeFileSync } from 'fs';
import pino from 'pino';
import {
  default as makeWASocket,
  DisconnectReason,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';

const PORT = 8787;
const TOKEN = process.env.WHATSAPP_BRIDGE_TOKEN || 'change-me';
const MAX_BUFFER = 5000;
const QR_PAGE = new URL('../../logs/whatsapp_qr.html', import.meta.url);

let sock = null;
let ready = false;
const messages = []; // rolling in-memory buffer of what arrived while linked

async function start() {
  const { state, saveCreds } = await useMultiFileAuthState('./auth');
  sock = makeWASocket({ auth: state, logger: pino({ level: 'silent' }) });

  sock.ev.on('creds.update', saveCreds);

  sock.ev.on('connection.update', (u) => {
    const { connection, lastDisconnect, qr } = u;
    if (qr) {
      console.log('\nScan this in WhatsApp > Settings > Linked Devices:\n');
      qrcode.generate(qr, { small: true });
      // Also write a self-refreshing page, since the terminal QR is hard to scan.
      QRCode.toDataURL(qr, { width: 360 }).then((url) => writeFileSync(QR_PAGE,
        `<meta http-equiv="refresh" content="5"><body style="font-family:sans-serif;text-align:center">` +
        `<h2>WhatsApp &rarr; Settings &rarr; Linked Devices &rarr; Link a Device</h2><img src="${url}"></body>`));
    }
    if (connection === 'open') {
      ready = true;
      writeFileSync(QR_PAGE, '<body style="font-family:sans-serif;text-align:center"><h2>Linked. You can close this tab.</h2></body>');
      console.log('WhatsApp bridge linked and ready.');
    }
    if (connection === 'close') {
      ready = false;
      const code = lastDisconnect?.error?.output?.statusCode;
      const retry = code !== DisconnectReason.loggedOut;
      console.log(`Connection closed (${code}). ${retry ? 'Reconnecting...' : 'Logged out - delete ./auth and re-link.'}`);
      if (retry) setTimeout(start, 3000);
    }
  });

  sock.ev.on('messages.upsert', ({ messages: batch }) => {
    for (const m of batch) {
      const text =
        m.message?.conversation ||
        m.message?.extendedTextMessage?.text ||
        m.message?.imageMessage?.caption ||
        '';
      if (!text) continue;
      messages.push({
        when: new Date((Number(m.messageTimestamp) || 0) * 1000).toISOString(),
        chat: m.key.remoteJid,
        from: m.key.fromMe ? 'me' : (m.pushName || m.key.participant || m.key.remoteJid),
        fromMe: !!m.key.fromMe,
        text,
      });
      if (messages.length > MAX_BUFFER) messages.shift();
    }
  });
}

const app = express();
app.use(express.json());
app.use((req, res, next) => {
  if (req.get('x-jarvis-token') !== TOKEN) return res.status(401).json({ error: 'bad token' });
  next();
});

app.get('/status', (_req, res) => res.json({ ready, buffered: messages.length }));

app.get('/messages', (req, res) => {
  const limit = Number(req.query.limit || 50);
  const q = (req.query.q || '').toString().toLowerCase();
  const chat = (req.query.chat || '').toString().toLowerCase();
  let out = messages;
  if (q) out = out.filter((m) => m.text.toLowerCase().includes(q));
  if (chat) out = out.filter((m) => (m.chat || '').toLowerCase().includes(chat));
  res.json(out.slice(-limit));
});

app.get('/chats', async (_req, res) => {
  try {
    const store = sock?.store?.chats?.all?.() || [];
    if (store.length) return res.json(store.map((c) => ({ id: c.id, name: c.name })));
    const seen = new Map();
    for (const m of messages) if (!seen.has(m.chat)) seen.set(m.chat, m.from);
    res.json([...seen].map(([id, name]) => ({ id, name })));
  } catch (e) {
    res.status(500).json({ error: String(e) });
  }
});

app.post('/send', async (req, res) => {
  if (!ready) return res.status(503).json({ error: 'bridge not linked yet' });
  const { to, text } = req.body || {};
  if (!to || !text) return res.status(400).json({ error: 'need to + text' });
  const jid = to.includes('@') ? to : `${to.replace(/[^0-9]/g, '')}@s.whatsapp.net`;
  try {
    await sock.sendMessage(jid, { text });
    res.json({ ok: true, to: jid });
  } catch (e) {
    res.status(500).json({ error: String(e) });
  }
});

app.listen(PORT, '127.0.0.1', () => console.log(`Jarvis WhatsApp bridge on 127.0.0.1:${PORT}`));
start();
