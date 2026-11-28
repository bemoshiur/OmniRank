import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Home",
  // Shown in search results.
  description: "Old description",
  openGraph: {
    title: "Home",
  },
};

export default function Home() {
  return (
    <main>
      <h1>Acme widgets</h1>
    </main>
  );
}
