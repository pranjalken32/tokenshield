"use strict";

const el = (id) => document.getElementById(id);
const headers = () => ({ Authorization: "Bearer " + el("key").value });
const statsKeys = ["requests", "cache_hits", "pii_redactions", "failovers", "injections_blocked", "estimated_cost_saved_usd"];
const dollars = new Intl.NumberFormat("en", { style: "currency", currency: "USD", maximumFractionDigits: 6 });

async function stats() {
  if (!el("key").value) return;
  const response = await fetch("/admin/stats", { headers: headers() });
  if (!response.ok) throw new Error("Statistics unavailable (" + response.status + ").");
  const data = await response.json();
  for (const key of statsKeys) {
    el(key).textContent = key === "estimated_cost_saved_usd" ? dollars.format(data[key]) : data[key];
  }
}

el("tester").addEventListener("submit", async (event) => {
  event.preventDefault();
  el("send").disabled = true;
  el("output").textContent = "Waiting for gateway…";
  try {
    const models = await fetch("/v1/models", { headers: headers() });
    if (!models.ok) throw new Error("Cannot access the gateway (" + models.status + ").");
    const { data } = await models.json();
    const response = await fetch("/v1/chat/completions", {
      method: "POST",
      headers: {
        ...headers(),
        "Content-Type": "application/json",
        "X-TokenShield-Cache": el("cache").checked ? "allow" : "bypass",
      },
      body: JSON.stringify({ model: data[0].id, messages: [{ role: "user", content: el("prompt").value }] }),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error.message + " (" + response.status + ").");
    el("cache-status").textContent = "Cache " + response.headers.get("X-TokenShield-Cache");
    el("provider").textContent = "Provider " + response.headers.get("X-TokenShield-Provider");
    el("route").textContent = "Route " + response.headers.get("X-TokenShield-Route") +
      " · " + response.headers.get("X-TokenShield-Complexity");
    el("injection").textContent = "Injection " + response.headers.get("X-TokenShield-Injection-Score");
    el("redactions").textContent = "Redactions " + response.headers.get("X-TokenShield-Redactions");
    el("latency").textContent = "Latency " + response.headers.get("X-TokenShield-Latency-Ms") + " ms";
    el("output").textContent = body.choices[0].message.content;
    await stats();
  } catch (error) {
    el("output").textContent = error.message;
  } finally {
    el("send").disabled = false;
  }
});

el("refresh").addEventListener("click", () => stats().catch((error) => {
  el("output").textContent = error.message;
}));

fetch("/health").then(async (response) => {
  if (!response.ok) throw new Error();
  const health = await response.json();
  el("health").textContent = "Operational · " + health.storage;
}).catch(() => { el("health").textContent = "Gateway unavailable"; });

setInterval(() => { if (!document.hidden) stats().catch(() => {}); }, 10000);
