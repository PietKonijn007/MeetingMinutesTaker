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
        app: 'var(--bg-app)',
        surface: 'var(--bg-surface)',
        raised: 'var(--bg-raised)',
        'surface-hover': 'var(--bg-surface-hover)',
        'border-subtle': 'var(--border-subtle)',
        'border-soft': 'var(--border-soft)',
        'text-primary': 'var(--text-primary)',
        'text-secondary': 'var(--text-secondary)',
        'text-muted': tintable('--text-muted'),
        accent: tintable('--accent'),
        'accent-hover': 'var(--accent-hover)',
        ring: 'var(--ring)',
        'accent-tint': 'var(--accent-tint)',
        'on-accent': 'var(--on-accent)',
        fill: 'var(--fill)',
        'fill-hover': 'var(--fill-hover)',
        'on-fill': 'var(--on-fill)',
        success: 'var(--success)',
        warning: 'var(--warning)',
        danger: tintable('--danger')
      },
      borderRadius: { DEFAULT: '4px', md: '6px', lg: '7px', xl: '10px', '2xl': '12px' },
      fontSize: {
        '2xl': ['1.625rem', { lineHeight: '1.2', letterSpacing: '-0.02em' }],
        // The name of a meeting, a person or a series
        title: ['1.6875rem', { lineHeight: '1.2', letterSpacing: '-0.025em', fontWeight: '600' }],
        // Text to read, such as the summary. text-sm is for the interface.
        read: ['0.9375rem', '1.55'],
      },
      fontFamily: {
        sans: ['Geist', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'system-ui', 'sans-serif'],
        mono: ['Geist Mono', 'ui-monospace', 'SF Mono', 'Menlo', 'monospace']
      }
    }
  },
  plugins: []
};
