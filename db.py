import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_PATH = Path(__file__).resolve().parent / "vouch_agent.db"


@contextmanager
def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create tables if they do not exist and seed initial data if empty."""
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS vendors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                gstin TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_id INTEGER NOT NULL,
                invoice_no TEXT NOT NULL,
                invoice_date TEXT NOT NULL,
                taxable_amount REAL NOT NULL,
                tax_rate REAL NOT NULL,
                tax_amount REAL NOT NULL,
                total REAL NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('draft', 'approved')),
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (vendor_id) REFERENCES vendors(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (vendor_id) REFERENCES vendors(id) ON DELETE CASCADE
            );
            """
        )

    seed_if_empty()


def seed_if_empty() -> None:
    """Seed 4 realistic Indian vendors and 2-3 past bills each if vendors table is empty."""
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM vendors").fetchone()[0]
        if count > 0:
            return

        vendors_data = [
            ("ABC Traders", "27AABCA1234F1Z5"),
            ("Mehta Logistics Pvt Ltd", "29AABCM5678K1Z2"),
            ("Surya Packaging Industries", "24AAACS9012M1Z8"),
            ("Kaveri Office Supplies", "33AAACK3456P1Z1"),
        ]

        vendor_ids: Dict[str, int] = {}
        for name, gstin in vendors_data:
            cur = conn.execute(
                "INSERT INTO vendors (name, gstin) VALUES (?, ?)",
                (name, gstin),
            )
            vendor_ids[name] = cur.lastrowid

        # Realistic Indian GST rates: 5%, 12%, 18%
        bills_data = [
            # ABC Traders (3 bills, NO memories)
            ("ABC Traders", "ABC/2026/001", "2026-10-05", 10000.0, 18.0, "approved"),
            ("ABC Traders", "ABC/2026/014", "2026-11-12", 25000.0, 12.0, "approved"),
            ("ABC Traders", "ABC/2026/029", "2026-12-01", 8500.0, 18.0, "draft"),
            # Mehta Logistics Pvt Ltd (2 bills)
            ("Mehta Logistics Pvt Ltd", "ML/26-27/102", "2026-10-18", 40000.0, 5.0, "approved"),
            ("Mehta Logistics Pvt Ltd", "ML/26-27/145", "2026-11-25", 18000.0, 5.0, "approved"),
            # Surya Packaging Industries (3 bills)
            ("Surya Packaging Industries", "SPI-884", "2026-09-28", 15000.0, 12.0, "approved"),
            ("Surya Packaging Industries", "SPI-912", "2026-11-03", 22000.0, 12.0, "approved"),
            ("Surya Packaging Industries", "SPI-940", "2026-12-08", 12500.0, 18.0, "draft"),
            # Kaveri Office Supplies (2 bills)
            ("Kaveri Office Supplies", "KOS/2026/310", "2026-10-22", 6000.0, 18.0, "approved"),
            ("Kaveri Office Supplies", "KOS/2026/355", "2026-11-30", 4500.0, 12.0, "approved"),
        ]

        for vendor_name, invoice_no, invoice_date, taxable, rate, status in bills_data:
            tax_amount = round(taxable * (rate / 100.0), 2)
            total = round(taxable + tax_amount, 2)
            conn.execute(
                """
                INSERT INTO bills (
                    vendor_id, invoice_no, invoice_date,
                    taxable_amount, tax_rate, tax_amount, total, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    vendor_ids[vendor_name],
                    invoice_no,
                    invoice_date,
                    taxable,
                    rate,
                    tax_amount,
                    total,
                    status,
                ),
            )


def get_vendors() -> List[Dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, name, gstin, created_at FROM vendors ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_vendor_by_name(vendor_name: str) -> Optional[Dict[str, Any]]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, name, gstin, created_at FROM vendors WHERE LOWER(name) = LOWER(?)",
            (vendor_name,),
        ).fetchone()
        return dict(row) if row else None


def get_bills() -> List[Dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                b.id,
                b.vendor_id,
                v.name AS vendor_name,
                b.invoice_no,
                b.invoice_date,
                b.taxable_amount,
                b.tax_rate,
                b.tax_amount,
                b.total,
                b.status,
                b.created_at
            FROM bills b
            JOIN vendors v ON v.id = b.vendor_id
            ORDER BY b.id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def add_memory(vendor_name: str, text: str) -> Dict[str, Any]:
    vendor = get_vendor_by_name(vendor_name)
    if not vendor:
        raise ValueError(f"Vendor not found: {vendor_name}")

    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO memories (vendor_id, text) VALUES (?, ?)",
            (vendor["id"], text),
        )
        row = conn.execute(
            "SELECT id, vendor_id, text, created_at FROM memories WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
        return dict(row)


def get_memories(vendor_name: str) -> List[str]:
    vendor = get_vendor_by_name(vendor_name)
    if not vendor:
        return []

    with get_connection() as conn:
        rows = conn.execute(
            "SELECT text FROM memories WHERE vendor_id = ? ORDER BY id ASC",
            (vendor["id"],),
        ).fetchall()
        return [r["text"] for r in rows]


def clear_memories(vendor_name: str) -> int:
    vendor = get_vendor_by_name(vendor_name)
    if not vendor:
        raise ValueError(f"Vendor not found: {vendor_name}")

    with get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM memories WHERE vendor_id = ?",
            (vendor["id"],),
        )
        return cur.rowcount
