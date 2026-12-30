// Cloudflare Worker Free: use a scheduled trigger, not R2 object expiration.
// Set HOMOLOG_URL as variable and CLEANUP_SECRET as a secret.
export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil((async () => {
      const url = new URL('/api/internal/storage/cleanup', env.HOMOLOG_URL);
      if (url.origin !== 'https://cortapramim-homolog-1024.onrender.com') throw Error('Only homologation is allowed');
      const r=await fetch(url, {method:'POST',headers:{Authorization:'Bearer '+env.CLEANUP_SECRET}});
      if(!r.ok) throw Error('Cleanup failed: '+r.status);
      const summary=await r.json();
      if(summary.failed) throw Error('Some deletions require retry');
    })());
  }
};
