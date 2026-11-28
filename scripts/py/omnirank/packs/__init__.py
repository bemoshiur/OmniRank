"""Blog and AI-product packs (spec sections 8 and 9).

Both packs are read-only: they inspect a project directory (and, for the blog pack,
an optional Search Console CSV export) and report findings. They write no files and
call no network. See docs/blog-pack.md and docs/ai-product-pack.md.
"""
