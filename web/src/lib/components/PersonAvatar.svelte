<script>
  /** @type {{ name: string, size?: 'xs' | 'sm' | 'md' | 'lg' }} */
  let { name = '', size = 'md' } = $props();

  const sizeClasses = {
    xs: 'w-[22px] h-[22px] text-xs tracking-tight',
    sm: 'w-7 h-7 text-xs',
    md: 'w-9 h-9 text-sm',
    lg: 'w-12 h-12 text-base'
  };

  function getInitials(name) {
    if (!name) return '?';
    const parts = name.trim().split(/\s+/);
    if (parts.length === 1) return parts[0][0].toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  const initials = $derived(getInitials(name));
  const classes = $derived(sizeClasses[size] || sizeClasses.md);
</script>

<div
  class="rounded-full flex items-center justify-center shrink-0 bg-[var(--bg-surface-hover)] ring-1 ring-[var(--border-subtle)] text-[var(--text-secondary)] {classes}"
  title={name}
  aria-label={name}
>
  {initials}
</div>
