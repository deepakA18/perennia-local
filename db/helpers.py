"""
Database helpers — CUID generation and common utilities.
"""

from cuid2 import cuid_wrapper

# CUID generator matching Prisma's @default(cuid())
generate_cuid = cuid_wrapper()
