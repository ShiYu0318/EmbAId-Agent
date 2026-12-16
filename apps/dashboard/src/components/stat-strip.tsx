import type { CSSProperties, ReactNode } from "react";

import { Sparkline } from "@/components/motion";

export type Stat = {
  label: string;
  value: ReactNode;
  delta?: ReactNode;
  trend?: number[];
};

export type MiniStat = { label: string; value: ReactNode };

/**
 * One card split into cells by hairlines, the way Stripe and Vercel show headline numbers:
 * reads as one row of facts instead of a wall of separate boxes. Secondary figures sit in a footer.
 */
export function StatStrip({ stats, minor }: { stats: Stat[]; minor?: MiniStat[] }) {
  return (
    <section className="stat-strip">
      <dl className="stat-strip__row">
        {stats.map((stat, index) => (
          <div key={stat.label} className="stat-strip__cell" style={{ "--i": index } as CSSProperties}>
            <dt className="metric-label">{stat.label}</dt>
            <dd className="stat-strip__value">{stat.value}</dd>
            {stat.delta ? <dd className="kpi__delta">{stat.delta}</dd> : null}
            {stat.trend ? (
              <dd className="stat-strip__trend">
                <Sparkline values={stat.trend} label={stat.label} />
              </dd>
            ) : null}
          </div>
        ))}
      </dl>
      {minor && minor.length > 0 ? (
        <dl className="stat-strip__minor">
          {minor.map((item) => (
            <div key={item.label}>
              <dt>{item.label}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </section>
  );
}
