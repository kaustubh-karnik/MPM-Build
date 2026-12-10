"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ReactNode } from "react";

import { AuthGate } from "@/components/AuthGate";
import { logout } from "@/lib/auth";

const NAV = [
  { href: "/settings/models", label: "Models & providers" },
  { href: "/settings/integrations", label: "Integrations" },
  { href: "/settings/system", label: "System & usage" },
];

export default function SettingsLayout({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  return (
    <AuthGate>
      <div className="settings-shell">
        <aside className="settings-nav">
          <Link href="/projects" className="settings-nav__back">
            ← Projects
          </Link>
          <h1 className="settings-nav__title">Settings</h1>
          <nav>
            {NAV.map((item) => (
              <Link
                key={item.href}
                href={item.href}
                className={`settings-nav__link ${pathname === item.href ? "settings-nav__link--active" : ""}`}
              >
                {item.label}
              </Link>
            ))}
          </nav>
          <button
            type="button"
            className="settings-nav__logout"
            onClick={async () => {
              await logout();
              router.replace("/login");
            }}
          >
            Sign out
          </button>
        </aside>
        <main className="settings-main">{children}</main>
      </div>
    </AuthGate>
  );
}
