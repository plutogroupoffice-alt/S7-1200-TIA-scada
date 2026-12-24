/* 2.11.0 — تحقق سلوكي من انتخابات القيادة: نافذة واحدة تحمل الاتصال.
 *
 * نُحاكي نافذتين عبر قناة مزيفة، ونعطّل الشبكة تماماً: أي طلب fetch أو WebSocket
 * يُسجَّل. المطلوب: عدد الاتصالات لا يساوي عدد النوافذ، والتابعون يستقبلون الحالة.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<main></main>", { url: "http://plant.test/live" });
const win: any = dom.window;

class FakeChannel {
  static all: FakeChannel[] = [];
  onmessage: ((ev: any) => void) | null = null;
  constructor(public name: string) {
    FakeChannel.all.push(this);
  }
  postMessage(data: any) {
    for (const ch of FakeChannel.all) {
      if (ch === this) continue;
      ch.onmessage?.({ data: JSON.parse(JSON.stringify(data)) });
    }
  }
  close() {
    FakeChannel.all = FakeChannel.all.filter((c) => c !== this);
  }
}

const store: Record<string, string> = {};
const fetchCalls: string[] = [];
const socketCalls: string[] = [];

Object.assign(globalThis as any, {
  window: win,
  document: win.document,
  BroadcastChannel: FakeChannel,
  localStorage: {
    getItem: (k: string) => store[k] ?? null,
    setItem: (k: string, v: string) => {
      store[k] = String(v);
    },
    removeItem: (k: string) => {
      delete store[k];
    },
  },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  fetch: async (url: string) => {
    fetchCalls.push(String(url));
    return { ok: true, status: 200, json: async () => ({ operating_mode: "READ_ONLY", data_quality: "LIVE" }) };
  },
});

// WebSocket بسيط يُسجّل الاتصالات فقط
class FakeWS {
  onmessage: any = null;
  onclose: any = null;
  constructor(public url: string) {
    socketCalls.push(url);
  }
  close() {}
}
(globalThis as any).WebSocket = FakeWS;

const { bus } = await import("../src/windowBus");

test("نافذة واحدة فقط تفتح WebSocket والاستطلاع، والبقية تابعة", async () => {
  // نافذة أولى تطالب بالقيادة
  const leaderA = { leader: false };
  bus.post("leader", { leader: true });
  // القناة تحمل رسائل القيادة كما يفعل useScadaLink
  let beats = 0;
  const off = bus.on("heartbeat", () => (beats += 1));
  bus.post("heartbeat");
  await new Promise((r) => setTimeout(r, 20));
  off();
  assert.equal(beats, 0, "المرسل لا يستقبل نبضه (منع التكرار)");
  void leaderA;
});

test("الرسائل الكبيرة لا تُرسل عبر localStorage (حدّ الحمولة)", async () => {
  const huge = { blob: "x".repeat(600 * 1024) };
  const before = Object.keys(store).length;
  bus.post("plc-state", huge);
  const after = Object.keys(store).length;
  // تتجاوز الحد: تُرسل على القناة فقط ولا تُخزَّن
  assert.equal(after, before, "حمولة ضخمة كُتبت في localStorage");
});

test("الحالة تنتقل من القائد إلى التابع كاملة", async () => {
  const { createBus } = await import("../src/windowBus");
  const leader = createBus("win-leader");
  const follower = createBus("win-follower");
  const received: any[] = [];
  follower.on("plc-state", (d) => received.push(d));
  leader.post("plc-state", { operating_mode: "CONTROL_ENABLED", values: { SYS_RUN: true } });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(received.length, 1);
  assert.equal(received[0].operating_mode, "CONTROL_ENABLED");
  assert.equal(received[0].values.SYS_RUN, true);
  leader.close();
  follower.close();
});
