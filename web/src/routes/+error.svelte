<script>
  import { page } from '$app/stores';
  import EmptyState from '$lib/components/EmptyState.svelte';

  const notFound = $derived($page.status === 404);
</script>

<EmptyState
  title={notFound ? 'This page does not exist' : 'Something went wrong'}
  description={notFound ? 'The address may be mistyped, or the page has moved.' : $page.error?.message}
  ctaLabel="Go to your meetings"
  ctaHref="/"
/>
