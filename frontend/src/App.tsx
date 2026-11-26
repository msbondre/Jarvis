import { useEffect, useState } from "react";
import { fetchHealth, type Health } from "./api";

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () =>
      fetchHealth()
        .then((h) => {
          setHealth(h);
          setError(null);
        })
        .catch((e: Error) => setError(e.message));
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, []);

  const status = error ? "error" : (health?.status ?? "connecting");

  return (
    <main className="app">
      <h1>JARVIS</h1>
      <p className="tagline">Phase 1 – foundation</p>

      <section className="card">
        <div className="row">
          <span>Backend</span>
          <span className={`badge ${status}`}>{error ? "unreachable" : status}</span>
        </div>
        {error && <p className="muted">Cannot reach the backend: {error}</p>}
        {health && (
          <>
            <div className="row">
              <span>Version</span>
              <span>{health.version}</span>
            </div>
            <div className="row">
              <span>Database</span>
              <span>{health.database.ok ? `ok (schema v${health.database.schema_version})` : "error"}</span>
            </div>
            <div className="row">
              <span>Ollama</span>
              <span>
                {health.ollama.ok
                  ? `ok – ${health.ollama.models.length} model(s)`
                  : "not reachable"}
              </span>
            </div>
            {health.ollama.ok && <p className="muted">{health.ollama.models.join(", ")}</p>}
          </>
        )}
      </section>
    </main>
  );
}
