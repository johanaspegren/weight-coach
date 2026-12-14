import { useState } from "react";
import toast from "react-hot-toast";

import { Card } from "../components/Card";
import { subscribePush } from "../services/push";
import { useProvidersHealth, useSyncGarmin, useSyncOura } from "../services/queries";
import type { ProviderHealth } from "../services/types";

export function Settings() {
  const syncGarmin = useSyncGarmin();
  const syncOura = useSyncOura();
  const [pushMsg, setPushMsg] = useState("");

  const enablePush = async () => {
    try {
      setPushMsg(await subscribePush());
    } catch (e) {
      setPushMsg((e as Error).message);
      toast.error((e as Error).message);
    }
  };

  return (
    <>
      <h1>Settings</h1>

      <HealthCard />

      <Card title="Wearable sync">
        <button
          className="ghost"
          onClick={() => syncGarmin.mutate()}
          disabled={syncGarmin.isPending}
        >
          {syncGarmin.isPending ? "Syncing…" : "Sync Garmin now"}
        </button>
        <button
          className="ghost"
          style={{ marginTop: 8 }}
          onClick={() => syncOura.mutate()}
          disabled={syncOura.isPending}
        >
          {syncOura.isPending ? "Syncing…" : "Sync Oura now"}
        </button>
        <div className="muted" style={{ marginTop: 8 }}>
          The worker also polls Garmin every 20 min automatically.
        </div>
      </Card>

      <Card title="Notifications">
        <button className="ghost" onClick={enablePush}>
          Enable 23:00 push
        </button>
        <div className="muted">{pushMsg}</div>
        <div className="muted" style={{ marginTop: 8 }}>
          Or use the Discord bot for the nightly nudge — it works everywhere without HTTPS.
        </div>
      </Card>

      <Card title="Data">
        <a href="/data/export.json" className="ghost small" style={{ display: "inline-block" }}>
          Download JSON
        </a>
        <a
          href="/data/export.csv.zip"
          className="ghost small"
          style={{ display: "inline-block", marginLeft: 6 }}
        >
          Download CSV zip
        </a>
      </Card>

      <Card title="About">
        <div className="muted">weight-coach · React + FastAPI · SQLite</div>
      </Card>
    </>
  );
}

function fmtAge(s: number | null): string {
  if (s == null) return "never";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

function ProviderRow({ p }: { p: ProviderHealth }) {
  const dot =
    p.status === "ok" ? "🟢" : p.status === "stale" ? "🟡" : "🔴";
  return (
    <div className="health-row">
      <div>
        <div>
          <span className="health-dot">{dot}</span>
          <strong>{p.source}</strong>
        </div>
        <div className="muted">
          last OK {fmtAge(p.age_seconds)}
          {p.error ? ` · ${p.error}` : ""}
        </div>
      </div>
      <div className="muted health-badge">{p.status}</div>
    </div>
  );
}

function HealthCard() {
  const q = useProvidersHealth();
  if (q.isLoading) return null;
  const rows = q.data ?? [];
  if (!rows.length) {
    return (
      <Card title="Provider health">
        <div className="muted">No sync attempts recorded yet.</div>
      </Card>
    );
  }
  const anyBad = rows.some((r) => r.status !== "ok");
  return (
    <Card
      title={
        <span>
          Provider health
          {anyBad && (
            <span className="source-badge garmin" style={{ marginLeft: 8 }}>
              needs attention
            </span>
          )}
        </span>
      }
    >
      {rows.map((p) => (
        <ProviderRow key={p.source} p={p} />
      ))}
      <div className="muted" style={{ marginTop: 10 }}>
        Thresholds: Oura 24h · Garmin 2h · Tuya 1h · scale-sniffer 20 min.
      </div>
    </Card>
  );
}
