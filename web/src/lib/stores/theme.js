import { writable } from 'svelte/store';
import { browser } from '$app/environment';

function createThemeStore() {
  // Dark until you choose the light one, whatever the system uses.
  const getInitialTheme = () => (browser && localStorage.getItem('theme')) || 'dark';

  const { subscribe, set, update } = writable(getInitialTheme());

  if (browser) {
    // Apply on initial load
    subscribe((theme) => {
      applyTheme(theme);
    });
  }

  function applyTheme(theme) {
    if (!browser) return;
    document.documentElement.setAttribute('data-theme', theme);
    if (theme === 'dark') {
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.classList.remove('dark');
    }
  }

  return {
    subscribe,
    toggle: () => {
      update((current) => {
        const next = current === 'light' ? 'dark' : 'light';
        if (browser) {
          localStorage.setItem('theme', next);
          applyTheme(next);
        }
        return next;
      });
    },
    set: (theme) => {
      if (browser) {
        localStorage.setItem('theme', theme);
        applyTheme(theme);
      }
      set(theme);
    }
  };
}

export const theme = createThemeStore();
