import React from "react";

export default function EvidenceDate({ value }) {
  if (!value) return null;
  const monthOnly = /^\d{4}-\d{2}$/.test(value);
  const date = new Date(`${value}${monthOnly ? "-01" : ""}T00:00:00Z`);
  if (Number.isNaN(date.getTime()) || !date.toISOString().startsWith(value)) return <>{value}</>;
  const options = { year: "numeric", month: "long", timeZone: "UTC" };
  if (!monthOnly) options.day = "numeric";
  return <time dateTime={value}>{date.toLocaleDateString(undefined, options)}</time>;
}
