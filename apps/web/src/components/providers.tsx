"use client";

import { RouterProvider, Toast } from "@heroui/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

export function Providers({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 15_000, retry: 1, refetchOnWindowFocus: true },
        },
      }),
  );

  return (
    <RouterProvider navigate={(href) => router.push(href)}>
      <QueryClientProvider client={client}>
        {children}
        <Toast.Provider placement="bottom" aria-label="通知" />
      </QueryClientProvider>
    </RouterProvider>
  );
}
