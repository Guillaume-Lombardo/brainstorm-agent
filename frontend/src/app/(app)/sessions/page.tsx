import type { Metadata } from "next";

import { AppHeader } from "@/components/app-header";
import { Brand } from "@/components/brand";
import { SessionsList } from "@/components/sessions/sessions-list";
import { getMessages } from "@/lib/preferences";

export async function generateMetadata(): Promise<Metadata> {
  return { title: (await getMessages()).sessions.title };
}

export default async function SessionsPage() {
  const { brand } = await getMessages();
  return (
    <div className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col">
      <AppHeader>
        <Brand name={brand.name} className="basis-full text-lg leading-none sm:flex-1 sm:basis-0" />
      </AppHeader>
      <main className="min-h-0 flex-1 px-3 pt-1 pb-10 lg:overflow-y-auto">
        <SessionsList />
      </main>
    </div>
  );
}
