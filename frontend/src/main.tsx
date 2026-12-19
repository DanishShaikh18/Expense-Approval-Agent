import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Layers,
  LayoutDashboard,
  ReceiptText,
  ScanSearch,
  ListChecks,
  Workflow,
  ChartNoAxesCombined,
  LogOut,
  RefreshCw,
  Plus,
  ArrowRight,
  Wallet,
  Clock3,
  CircleCheck,
  CircleX,
  Search,
  ChevronsUpDown,
} from "lucide-react";
import "@fontsource-variable/inter";
import "./style.css";
import {
  api,
  authenticate,
  list,
  useLoad,
  money,
  label,
  type Nav,
  type Row,
  type Session,
  type Report,
} from "./data";
import { Submit, Evaluation } from "./other";
import { Investigation, Inspector } from "./case";

const pages = [
  "Overview",
  "Submit expense",
  "Investigation",
  "Review queue",
  "Workflow inspector",
  "AI evaluation",
];
const icons = [
  LayoutDashboard,
  ReceiptText,
  ScanSearch,
  ListChecks,
  Workflow,
  ChartNoAxesCombined,
];
function Logo() {
  return (
    <div className="logo">
      <i>
        <Layers />
      </i>
      Ledger<span>AI</span>
    </div>
  );
}
function App() {
  const [session, set] = useState<Session>(),
    [error, fail] = useState(""),
    [busy, wait] = useState(false);
  if (session)
    return (
      <Workspace
        session={session}
        logout={() => {
          authenticate("");
          set(undefined);
        }}
      />
    );
  return (
    <div className="login">
      <form
        className="panel"
        onSubmit={async (e) => {
          e.preventDefault();
          wait(true);
          fail("");
          authenticate(String(new FormData(e.currentTarget).get("key")));
          try {
            set(await api<Session>("/session"));
          } catch {
            authenticate("");
            fail("Could not sign in. Check your local key and server.");
          } finally {
            wait(false);
          }
        }}
      >
        <Logo />
        <h1>Expense intelligence</h1>
        <p>
          Sign in with your employee or reviewer key from{" "}
          <code>data/api-keys.json</code>.
        </p>
        <label>
          Local access key
          <input type="password" required name="key" autoComplete="off" />
        </label>
        {error && <p role="alert">{error}</p>}
        <button className="primary" disabled={busy}>
          {busy ? "Connecting…" : "Open workspace"}
          <ArrowRight />
        </button>
      </form>
    </div>
  );
}
function Workspace({
  session,
  logout,
}: {
  session: Session;
  logout: () => void;
}) {
  const [page, go] = useState(0),
    [id, pick] = useState(""),
    [version, bump] = useState(0);
  const { data: rows, error } = useLoad(list, String(version));
  function open(p: number, cid?: string) {
    if (cid) pick(cid);
    go(p);
    window.scrollTo(0, 0);
  }
  const refresh = () => bump((n) => n + 1);
  const props = { session, rows: rows ?? [], open, refresh };
  const selected = id || rows?.[0]?.id || "";
  const pending = rows?.filter((r) => r.status === "review").length;
  return (
    <div className="shell">
      <aside>
        <Logo />
        <nav>
          {pages.map((name, i) => {
            const Icon = icons[i];
            return i === 4 && !session.manager ? null : (
              <React.Fragment key={name}>
                {(i === 0 || i === 4) && (
                  <small>{i ? "Intelligence" : "Workspace"}</small>
                )}
                <button
                  aria-current={page === i ? "page" : undefined}
                  onClick={() => open(i)}
                >
                  <Icon />
                  {name}
                  {i === 3 && !!pending && <b>{pending}</b>}
                </button>
              </React.Fragment>
            );
          })}
        </nav>
        <div className="user">
          <i>{session.manager ? "M" : "E"}</i>
          <div>
            {session.user}
            <p>{session.manager ? "Manager" : "Employee"}</p>
          </div>
          <button title="Sign out" onClick={logout}>
            <LogOut />
          </button>
        </div>
      </aside>
      <main>
        <header>
          <div>
            <strong>Expenses</strong> / {pages[page]}
          </div>
          <div className="row">
            <span className="online">Local workspace</span>
            <button title="Refresh data" onClick={refresh}>
              <RefreshCw />
            </button>
          </div>
        </header>
        <article>
          <div className="spread">
            <h1>{pages[page]}</h1>
            {page !== 1 && (
              <button className="primary" onClick={() => open(1)}>
                <Plus />
                New expense
              </button>
            )}
          </div>
          {error ? (
            <p role="alert">{error}</p>
          ) : !rows ? (
            <p>Loading claims…</p>
          ) : page === 0 ? (
            <Overview {...props} />
          ) : page === 1 ? (
            <Submit {...props} />
          ) : page === 3 ? (
            <Queue {...props} />
          ) : page === 5 ? (
            <Evaluation rows={rows} />
          ) : !rows.length ? (
            <Empty />
          ) : (
            <>
              <div className="row pick">
                <label>
                  Claim
                  <select
                    value={selected}
                    onChange={(e) => pick(e.target.value)}
                  >
                    {rows.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.id} · {r.employee_id} ·{" "}
                        {money(r.amount_minor, r.currency)}
                      </option>
                    ))}
                  </select>
                </label>
                {session.manager && (
                  <button onClick={() => open(page === 2 ? 4 : 2, selected)}>
                    {page === 2 ? pages[4] : pages[2]}
                    <ArrowRight />
                  </button>
                )}
              </div>
              {page === 2 ? (
                <Investigation key={selected} id={selected} {...props} />
              ) : (
                <Inspector key={selected} id={selected} {...props} />
              )}
            </>
          )}
        </article>
      </main>
    </div>
  );
}
function Empty() {
  return (
    <div className="empty">
      <ReceiptText />
      <h3>No workflow claims yet</h3>Submit a receipt to start an investigation.
    </div>
  );
}
export function Badge({ status }: { status: string }) {
  return (
    <span className={"badge " + status}>
      {status === "review" ? "In review" : status}
    </span>
  );
}
function Claims({ rows, open }: Pick<Nav, "rows" | "open">) {
  return !rows.length ? (
    <Empty />
  ) : (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {[
              "Claim",
              "Employee",
              "Expense date",
              "Category",
              "Amount",
              "Status",
              "",
            ].map((t) => (
              <th key={t}>{t}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>
                <button className="link" onClick={() => open(2, r.id)}>
                  {r.id}
                </button>
              </td>
              <td>{r.employee_id}</td>
              <td>{r.expense_date}</td>
              <td>{label(r.category)}</td>
              <td>
                <strong>{money(r.amount_minor, r.currency)}</strong>
              </td>
              <td>
                <Badge status={r.status} />
              </td>
              <td>
                {!!r.risks?.length && (
                  <span className="warn">Risk flagged</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
function Queue({ rows, open }: Nav) {
  const [query, q] = useState(""),
    [status, s] = useState("review"),
    [sort, order] = useState("Newest");
  const items = rows.filter(
    (r) =>
      (!status || r.status === status) &&
      [r.id, r.employee_id, r.category, ...(r.risks ?? [])]
        .join(" ")
        .toLowerCase()
        .includes(query.toLowerCase()),
  );
  if (sort === "Amount")
    items.sort(
      (a, b) =>
        a.currency.localeCompare(b.currency) || b.amount_minor - a.amount_minor,
    );
  if (sort === "Date")
    items.sort((a, b) => b.expense_date.localeCompare(a.expense_date));
  return (
    <section>
      <div className="row">
        <Search />
        <input
          placeholder="Claim, employee, category or risk"
          aria-label="Search claims"
          value={query}
          onChange={(e) => q(e.target.value)}
        />
        <select
          aria-label="Status"
          value={status}
          onChange={(e) => s(e.target.value)}
        >
          <option value="">All statuses</option>
          {["review", "processing", "approved", "rejected"].map((k) => (
            <option key={k}>{k}</option>
          ))}
        </select>
        <ChevronsUpDown />
        <select
          aria-label="Sort"
          value={sort}
          onChange={(e) => order(e.target.value)}
        >
          <option>Newest</option>
          <option>Date</option>
          <option>Amount</option>
        </select>
      </div>
      <h3>{items.length} matching claims</h3>
      {items.length ? (
        <Claims rows={items} open={open} />
      ) : (
        <p>No matches. Change the filters to see other claims.</p>
      )}
    </section>
  );
}
function Overview({ rows, open, session }: Nav) {
  const { data, error } = useLoad(() => api<Report>("/overview"), "");
  const [currency, change] = useState("USD"),
    [range, months] = useState(12);
  if (!data) return <p>{error || "Loading ledger…"}</p>;
  const periods = [
    ...new Set(
      data.rows.filter((r) => r.currency === currency).map((r) => r.period),
    ),
  ]
    .sort()
    .slice(-range);
  const ledger = data.rows.filter(
    (r) => r.currency === currency && periods.includes(r.period),
  );
  const approved = ledger.filter((r) => r.status === "approved");
  const caps = data.budgets.filter(
    (r) => r.currency === currency && periods.includes(r.period),
  );
  const departments = [...new Set([...ledger, ...caps].map((r) => r.name))]
    .map((name) => ({
      name,
      used:
        approved
          .filter((r) => r.name === name)
          .reduce((a, b) => a + b.amount, 0) +
        ledger.filter((r) => r.name === name).reduce((a, b) => a + b.held, 0),
      cap: caps.filter((r) => r.name === name).reduce((a, b) => a + b.cap, 0),
    }))
    .sort((a, b) => b.used - a.used);
  const series = periods.map((p) =>
    approved.filter((r) => r.period === p).reduce((a, b) => a + b.amount, 0),
  );
  const top = Math.max(...series, 1) * 1.12;
  const points = series.map((v, i) => [
    70 + (510 * i) / Math.max(series.length - 1, 1),
    180 - (165 * v) / top,
  ]);
  const path = points
    .map(([x, y], i) => (i ? "L" : "M") + x + " " + y)
    .join(" ");
  return (
    <>
      <div className="spread">
        <p>
          {session.manager ? "Organization" : "Personal"} ledger · Includes
          synthetic history
        </p>
        <div className="row">
          <select
            aria-label="Currency"
            value={currency}
            onChange={(e) => change(e.target.value)}
          >
            {["USD", "EUR", "GBP", "INR"].map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
          <select
            aria-label="Periods"
            value={range}
            onChange={(e) => months(+e.target.value)}
          >
            {[3, 6, 12].map((n) => (
              <option key={n} value={n}>
                Latest {n} periods
              </option>
            ))}
          </select>
        </div>
      </div>
      <div className="cards">
        {["", "approved", "review", "rejected"].map((s, i) => {
          const Icon = [Wallet, CircleCheck, Clock3, CircleX][i],
            items = ledger.filter((r) => !s || r.status === s),
            count = items.reduce((a, b) => a + b.count, 0);
          return (
            <section key={s}>
              <div className="row">
                <i className={s}>
                  <Icon />
                </i>
                {["Submitted", "Approved", "Pending review", "Rejected"][i]}
              </div>
              <h2>
                {money(
                  items.reduce((a, b) => a + b.amount, 0),
                  currency,
                )}
              </h2>
              <p>
                {count.toLocaleString()} {count === 1 ? "claim" : "claims"}
              </p>
            </section>
          );
        })}
      </div>
      <div className="split">
        <section>
          <h3>Approved spending</h3>
          <p>
            {periods.length
              ? periods[0].slice(0, 7) + " — " + periods.at(-1)?.slice(0, 7)
              : "No ledger entries in this currency"}
          </p>
          {!!points.length && (
            <>
              <svg
                className="chart"
                viewBox="0 0 600 215"
                role="img"
                aria-label="Monthly approved expenses"
              >
                <defs>
                  <linearGradient id="fill" x2="0" y2="1">
                    <stop stopColor="#6366f1" stopOpacity=".28" />
                    <stop offset="1" stopColor="#6366f1" stopOpacity=".01" />
                  </linearGradient>
                </defs>
                {[15, 70, 125, 180].map((y) => (
                  <g key={y}>
                    <text
                      x="47"
                      y={y + 4}
                      fontSize="12"
                      fill="#667085"
                      textAnchor="end"
                    >
                      {new Intl.NumberFormat("en", {
                        notation: "compact",
                        maximumFractionDigits: 1,
                      }).format((top * (180 - y)) / 16500)}
                    </text>
                    <path
                      d={"M55 " + y + "H600"}
                      stroke="#dddfea"
                      strokeDasharray="4 4"
                    />
                  </g>
                ))}
                <path d={path + "V180 H70Z"} fill="url(#fill)" />
                <path
                  d={path}
                  fill="none"
                  stroke="#5755d9"
                  strokeWidth="3.5"
                  strokeLinejoin="round"
                />
                {points.map(([x, y], i) => (
                  <g key={i}>
                    <circle
                      cx={x}
                      cy={y}
                      r="5"
                      fill="white"
                      stroke="#5755d9"
                      strokeWidth="3"
                    >
                      <title>{money(series[i], currency)}</title>
                    </circle>
                    <text
                      x={x}
                      y={205}
                      textAnchor="middle"
                      fontSize="13"
                      fill="#667085"
                    >
                      {new Date(periods[i] + "T12:00").toLocaleDateString(
                        "en",
                        { month: "short" },
                      )}
                    </text>
                  </g>
                ))}
              </svg>
              <details>
                <summary>Monthly totals</summary>
                {periods.map((p, i) => (
                  <p key={p}>
                    {p.slice(0, 7)} · {money(series[i], currency)}
                  </p>
                ))}
              </details>
            </>
          )}
        </section>
        <section>
          <h3>Department spending</h3>
          <p>Approved + held {session.manager ? "· % of budget" : ""}</p>
          {departments.map((d) => (
            <div className="dept" key={d.name}>
              <div className="spread">
                <strong>{d.name}</strong>
                <span>
                  {money(d.used, currency)}{" "}
                  {d.cap
                    ? " · " + Math.round((d.used / d.cap) * 100) + "%"
                    : ""}
                </span>
              </div>
              <progress max={d.cap || Math.max(1, d.used)} value={d.used} />
            </div>
          ))}
        </section>
      </div>
      <section>
        <div className="spread">
          <h3>Recent workflows</h3>
          <button className="link" onClick={() => open(3)}>
            Review queue <ArrowRight />
          </button>
        </div>
        <p>
          All periods and currencies{" "}
          {session.manager
            ? " · " +
              rows.filter((r) => r.risks?.length).length +
              " with risk signals"
            : ""}
        </p>
        <Claims rows={rows.slice(0, 6)} open={open} />
        {rows.some((r) => r.finished_at) && (
          <details>
            <summary>Recent decisions</summary>
            <Claims
              rows={rows
                .filter((r) => r.finished_at)
                .sort((a, b) => b.finished_at!.localeCompare(a.finished_at!))
                .slice(0, 5)}
              open={open}
            />
          </details>
        )}
      </section>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
