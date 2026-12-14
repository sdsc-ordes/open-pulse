import React from "react";
import Link from "@docusaurus/Link";
import styles from "./styles.module.css";

/**
 * Borderless SDSC cards linking to documentation pages.
 *
 *   <DocCards items={[{ title, description, to, label? }]} />
 *
 * `label` is an optional small uppercase eyebrow (the SDSC label pattern).
 */
export default function DocCards({ items }) {
  return (
    <div className={styles.grid}>
      {items.map((item) => (
        <Link key={item.to} to={item.to} className={styles.card}>
          {item.label ? <span className={styles.label}>{item.label}</span> : null}
          <span className={styles.title}>{item.title}</span>
          {item.description ? <span className={styles.description}>{item.description}</span> : null}
          <span className={styles.more} aria-hidden="true">
            Read more
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M5 12h14" />
              <path d="m12 5 7 7-7 7" />
            </svg>
          </span>
        </Link>
      ))}
    </div>
  );
}
