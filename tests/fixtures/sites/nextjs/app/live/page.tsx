import type { Metadata } from "next";

export async function generateMetadata(): Promise<Metadata> {
  const data = await fetch("https://api.example.invalid/live").then((r) => r.json());
  return { title: data.title };
}

export default function Live() {
  return <main>Live</main>;
}
