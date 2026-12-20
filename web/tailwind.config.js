// Makes bg-accent/10 work. Tailwind can't add opacity to a plain var(), so
// bg-[var(--accent)]/10 and bg-opacity-10 have no effect.
const tintable = (name) =>
  `color-mix(in srgb, var(${name}) calc(<alpha-value> * 100%), transparent)`;

/** @type {import('tailwindcss').Config} */
export default {
  content: ['./src/**/*.{html,js,svelte,ts}'],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        surface: 'var(--bg-surface)',
        'surface-hover': 'var(--bg-surface-hover)',
        'border-subtle': 'var(--border-subtle)',
        'text-primary': 'var(--text-primary)',
        'text-secondary': 'var(--text-secondary)',
        'text-muted': tintable('--text-muted'),
        accent: tintable('--accent'),
        'accent-hover': 'var(--accent-hover)',
        'on-accent': 'var(--on-accent)',
        success: 'var(--success)',
        warning: 'var(--warning)',
        danger: tintable('--danger')
      },
      borderRadius: { DEFAULT: '3px', md: '4px', lg: '4px', xl: '6px', '2xl': '8px' },
      fontSize: {
        '2xl': ['1.625rem', { lineHeight: '1.2', letterSpacing: '-0.01em' }],
        // Text to read, such as the summary. text-sm is for the interface.
        read: ['0.9375rem', '1.55'],
      },
      fontFamily: {
        sans: ['IBM Plex Sans', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'system-ui', 'sans-serif']
      }
    }
  },
  plugins: []
};
