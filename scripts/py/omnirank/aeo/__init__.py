"""On-page answer-engine (AEO) checks with sourced diff proposals (spec section 7).

Nothing here writes a file and nothing here invents copy: every proposed sentence is
text already on the page, moved or restated; anything that needs a fact the page
does not contain becomes an `<!-- OMNIRANK-TODO: ... -->` block. See docs/aeo-onpage.md.
"""
from .propose import AeoResult, analyse

__all__ = ["AeoResult", "analyse"]
