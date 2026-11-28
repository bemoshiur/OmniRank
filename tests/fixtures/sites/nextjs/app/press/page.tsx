import type { Metadata } from "next";

const base = { title: "Press" };

export const metadata: Metadata = {
  ...base,
  description: "Press kit",
};

export default function Press() {
  return (
    <main>
      <h1>Press</h1>
    </main>
  );
}
