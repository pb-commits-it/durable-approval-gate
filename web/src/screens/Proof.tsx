import { useEffect, useState } from 'preact/hooks';
import { ciLink, loadProof, PLANNED, type ProofCase, type ProofView } from '../lib/proof';

/** What each case expects, in words; the case IDs and titles are the matrix's (tests/killtest/test_matrix.py). */
const EXPECT: Record<string, string> = {
  K1: 'Still Waiting. Nothing reserved, nothing written.',
  K2: 'Held as Approved; applies once after restart.',
  K3: 'Nothing written; still Approved; applies once after restart.',
  K4: 'Applied once; the restart applies nothing more.',
  K5: 'Registry reconciled before admission; every approval settles once.',
  R1: 'One receipt, one entry.',
  R2: 'One approval, one reservation.',
  R3: 'Commits first and is drained, or is refused with no 200.',
  R4: 'The second reservation is refused by the unique index.',
  R5: 'Refused at approval: Rejected with a reason, nothing reserved.',
  R6: 'Settles as DomainConflict; no ledger change.',
  R7: 'Drained to Applied or DomainConflict before the pointer moves.',
  N1: 'Refused with 409; the demo shows as incomplete.',
  N2: 'Fails closed; the demo shows as incomplete.',
  N3: 'Refused. There is no plain-PID fallback.',
  N4: 'The demo shows as incomplete.',
  L1: 'No leftover children or descriptors after each kill and restart.',
  L2: 'No worker holds an inherited SQLite descriptor.',
  L3: 'Drains still get a recovery slot while every demo slot is taken.',
  L4: "The other sandbox completes; the wedged one's accepted work is kept.",
  L5: 'The drain waits for the reader, then the TRUNCATE completes.',
};

const GROUPS = [
  { id: 'm-kill', group: 'kill', title: 'Kill points', note: 'The worker is killed (SIGKILL through its pidfd) at each point where posting a credit can be interrupted.' },
  { id: 'm-race', group: 'race', title: 'Races', note: 'Two things happen at once, and each case allows one outcome.' },
  { id: 'm-neg', group: 'negative', title: 'Negative controls', note: 'These must fail, or show the demo as incomplete. A pass here is a bug.' },
  { id: 'm-life', group: 'lifecycle', title: 'Processes and storage', note: 'Children, descriptors, slots and the write-ahead log across many kills.' },
] as const;

const INVARIANTS = [
  'No ledger entry exists without an applied receipt.',
  'At most one ledger entry per action.',
  'One receipt per acknowledged approval, counted from the harness log of 200 responses.',
  'No action is left Approved after the drain.',
  'Every balance equals the sum of its ledger entries.',
  'Conflict receipts have no ledger entry.',
  "The killed pid's worker_run row shows signal 9.",
];

/** What each receipt will hold once the harness runs. No receipt exists yet. */
const FIELDS: [string, string][] = [
  ['schema', 'The report format, approval-gate.killtest.v1.'],
  ['case', 'The case ID from the tables above, such as K3.'],
  ['platform', 'The operating system and filesystem the run used.'],
  ['runs', 'How many times the case ran.'],
  ['acknowledged', 'Approvals the gate answered with 200.'],
  ['settled', 'How many settled as Applied and how many as DomainConflict.'],
  ['worker_run', "The killed worker's pid, start time (start_ticks) and exit signal."],
  ['invariants', 'How many of the invariants held, and how many failed.'],
  ['verdict', 'Pass or fail for the case.'],
];

function Matrix({ id, title, note, rows, proof }: { id: string; title: string; note: string; rows: typeof PLANNED; proof: ProofView }) {
  const results = proof.status === 'from CI receipts' && proof.file ? proof.file.cases : null;
  const of = (c: string): ProofCase | undefined => results?.find((x) => x.case === c);
  return (
    <section class="matrix" aria-labelledby={id}>
      <h2 id={id} class="matrix-h">
        {title}
      </h2>
      <p class="matrix-note">{note}</p>
      <table class="report-table">
        <thead>
          <tr>
            <th scope="col">Case</th>
            <th scope="col">Scenario</th>
            <th scope="col">Expected</th>
            {results && <th scope="col">CI runs</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const res = of(r.case);
            return (
              <tr key={r.case}>
                <th scope="row" class="mono">
                  {r.case}
                </th>
                <td data-k="Scenario">{res?.title ?? r.title}</td>
                <td data-k="Expected">{EXPECT[r.case]}</td>
                {results && (
                  <td data-k="CI runs" class="mono">
                    {res ? `${res.passed} of ${res.runs} passed${res.failed ? ` · ${res.failed} failed` : ''} · ${res.status}` : 'no receipt'}
                    {res?.ci_runs.map((u, i) =>
                      ciLink(u) ? (
                        <a key={u} class="ci-link" href={ciLink(u)!}>
                          {' '}
                          run {i + 1}
                        </a>
                      ) : null,
                    )}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

function Failures({ proof }: { proof: ProofView }) {
  const failed = proof.file?.cases.flatMap((c) => c.failures.map((f) => ({ c: c.case, f }))) ?? [];
  if (proof.status !== 'from CI receipts' || !failed.length) return null;
  return (
    <section class="matrix" aria-labelledby="m-fail">
      <h2 id="m-fail" class="matrix-h">
        Failed runs
      </h2>
      <p class="matrix-note">Every failed run stays in the report.</p>
      <ul class="fail-list">
        {failed.map(({ c, f }) => (
          <li key={`${c}-${f.run_id}`} class="mono">
            {c} · run {f.run_id} · {f.finished_at} · {f.invariant_violations} invariant violations{f.error ? ` · ${f.error}` : ''}
            {ciLink(f.ci_url) && (
              <a class="ci-link" href={ciLink(f.ci_url)!}>
                {' '}
                CI run
              </a>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function Proof() {
  const [proof, setProof] = useState<ProofView>({ status: 'to be measured', file: null, problems: [] });
  useEffect(() => {
    let live = true;
    void loadProof(import.meta.env.BASE_URL).then((p) => live && setProof(p));
    return () => {
      live = false;
    };
  }, []);
  const ran = proof.status === 'from CI receipts' && proof.file;
  const t = ran ? proof.file!.totals : null;
  return (
    <div class="proof" data-proof-status={proof.status}>
      <article class="sheet">
        <header class="sheet-head">
          <div class="sheet-title">
            <p class="eyebrow mono">Project 07 · {ran ? 'Crash tests' : 'Planned tests'}</p>
            <h1 class="sheet-h" tabIndex={-1}>
              {ran ? 'Crash tests from CI receipts' : 'Planned crash tests'}
            </h1>
            <p class="sheet-lead">
              {ran
                ? 'Every number below comes from the kill-test receipts written in Linux CI. Failed runs are listed, not hidden.'
                : "The console runs the approval gate's service. These crash tests run only in Linux CI, and they haven't run yet. Their results will appear here from the CI receipts."}
            </p>
          </div>
          <dl class="title-block">
            <div>
              <dt>Report format</dt>
              <dd class="mono">approval-gate.killtest.v1</dd>
            </div>
            <div>
              <dt>Status</dt>
              <dd>{ran ? `${t!.runs} runs · ${t!.passed} passed · ${t!.failed} failed` : 'Not run'}</dd>
            </div>
            <div class="tb-wide">
              <dt>Target platform</dt>
              <dd>
                {ran
                  ? proof.file!.environments.map((e) => `${e.kernel} · ${e.filesystem} · SQLite ${e.sqlite} · Python ${e.python} (${e.runs} runs)`).join('; ')
                  : 'Ubuntu 22.04 in CI; filesystem to be confirmed'}
              </dd>
            </div>
          </dl>
        </header>

        {ran ? (
          <p class="method">
            Acknowledged approvals: {t!.acknowledged_approvals}. Invariant violations: {t!.invariant_violations}. Receipts: {proof.file!.receipts.ci}{' '}
            from CI, {proof.file!.receipts.not_ci} from elsewhere (not counted), {proof.file!.receipts.invalid} unreadable (not counted).
          </p>
        ) : (
          <>
            <p class="no-results">No crash-test results yet.</p>
            <p class="method">
              When the harness runs, it will count runs, acknowledged approvals, credits settled exactly once, credits lost after a
              kill, credits posted twice, and invariant violations. Every number will be computed from the receipts, not typed in,
              and failed runs will stay in the report.
            </p>
          </>
        )}
        {proof.problems.length > 0 && (
          <div class="proof-problems" role="note">
            <p>The proof file was not used as results:</p>
            <ul>
              {proof.problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </div>
        )}

        {GROUPS.map((g) => (
          <Matrix key={g.id} id={g.id} title={g.title} note={g.note} rows={PLANNED.filter((c) => c.group === g.group)} proof={proof} />
        ))}
        <Failures proof={proof} />

        <div class="proof-low">
          <section class="invariants" aria-labelledby="inv-h">
            <h2 id="inv-h" class="matrix-h">
              Invariants
            </h2>
            <p class="matrix-note">Each receipt will list how many of these held.</p>
            <ol class="inv-list">
              {INVARIANTS.map((t, i) => (
                <li key={i}>
                  <span class="inv-n mono">I{i + 1}</span>
                  <span class="inv-t">{t}</span>
                </li>
              ))}
            </ol>
          </section>
          <section class="receipt" aria-labelledby="rc-h">
            <h2 id="rc-h" class="matrix-h">
              Receipts
            </h2>
            <p class="matrix-note">The harness writes one receipt per case run.</p>
            <details class="tech receipt-d">
              <summary class="receipt-s">Planned receipt fields</summary>
              <dl class="field-list">
                {FIELDS.map(([k, v]) => (
                  <div key={k}>
                    <dt class="mono">{k}</dt>
                    <dd>{v}</dd>
                  </div>
                ))}
              </dl>
            </details>
          </section>
        </div>
      </article>
    </div>
  );
}
