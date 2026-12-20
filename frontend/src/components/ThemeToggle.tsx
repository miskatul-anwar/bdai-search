import { useEffect, useState } from "react";
import { Moon, Sun } from "lucide-react";

function readIsDark(): boolean {
  if (typeof document === "undefined") return false;
  return document.documentElement.classList.contains("dark");
}

export function ThemeToggle() {
  const [dark, setDark] = useState<boolean>(readIsDark);

  useEffect(() => {
    const sync = () => setDark(readIsDark());
    window.addEventListener("et-theme-change", sync);
    return () => window.removeEventListener("et-theme-change", sync);
  }, []);

  const toggle = () => {
    const next = !document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", next);
    try {
      localStorage.setItem("et-theme", next ? "dark" : "light");
    } catch {
      // ignore storage failure
    }
    setDark(next);
    window.dispatchEvent(new CustomEvent("et-theme-change", { detail: { dark: next } }));
  };

  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={dark ? "Switch to light mode" : "Switch to dark mode"}
      title={dark ? "Light mode" : "Dark mode"}
      className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text)] cursor-pointer"
    >
      {dark ? <Sun className="h-[17px] w-[17px]" /> : <Moon className="h-[17px] w-[17px]" />}
    </button>
  );
}
