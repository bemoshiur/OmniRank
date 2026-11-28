import type { Metadata } from "next";

export const metadata: Metadata = {
  title: { absolute: "পুরনো শিরোনাম" },
  description: 'পুরনো বিবরণ',
};

export default function Bangla() {
  return (
    <main lang="bn">
      <h1>স্বাগতম</h1>
    </main>
  );
}
