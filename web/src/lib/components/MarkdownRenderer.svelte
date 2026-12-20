<script>
  import { marked } from 'marked';
  import DOMPurify from 'dompurify';
  import { browser } from '$app/environment';

  /** @type {{ content: string }} */
  let { content = '' } = $props();

  const rendered = $derived(() => {
    if (!content) return '';
    const raw = marked.parse(content, { breaks: true, gfm: true });
    if (browser) {
      return DOMPurify.sanitize(raw);
    }
    return raw;
  });
</script>

<!-- Styled by .markdown-content in app.css -->
<div class="markdown-content">
  {@html rendered()}
</div>
