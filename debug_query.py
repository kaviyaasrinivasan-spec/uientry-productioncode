# debug_query.py
import psycopg2
from psycopg2 import extras
from datetime import datetime

DB_CONFIG = {
    'dbname': 'workboosterprod',
    'user': 'sql_developer',
    'password': 'Dev@123',
    'host': '103.14.123.44',
    'port': 5432,
}
TABLE_NAME = 'workboosterprod.doc_processing_log'

def check_status():
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        print("Connected to DB")
        cur = conn.cursor(cursor_factory=extras.RealDictCursor)

        # 1. Count by status
        print("\n--- Status Counts ---")
        cur.execute(f"""
            SELECT data_extraction_status, erp_entry_status, COUNT(*) 
            FROM {TABLE_NAME} 
            GROUP BY data_extraction_status, erp_entry_status
        """)
        for row in cur.fetchall():
            print(f"Data: {row['data_extraction_status']} | ERP: {row['erp_entry_status']} | Count: {row['count']}")

        # 2. Check candidates for processing
        print("\n--- Candidates for main.py (Simulated) ---")
        sql = f"""
            SELECT doc_id, data_extraction_status, erp_entry_status, uploaded_on
            FROM {TABLE_NAME}
            WHERE UPPER(data_extraction_status) = 'COMPLETED'
              AND UPPER(erp_entry_status) IN ('NOT STARTED','IN PROGRESS','FIXED')
            ORDER BY uploaded_on ASC
            LIMIT 5
        """
        cur.execute(sql)
        rows = cur.fetchall()
        if not rows:
            print("No matching rows found for processing query!")
        else:
            print(f"Found {len(rows)} candidate(s). First 5:")
            for r in rows:
                print(f"  ID: {r['doc_id']} | ERP: {r['erp_entry_status']} | Uploaded: {r['uploaded_on']}")

        conn.close()

    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    check_status()
