import sqlite3
conn = sqlite3.connect('data/ceo-agent.db')
cursor = conn.cursor()
cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = cursor.fetchall()
print('Tables:', [t[0] for t in tables])
for t in tables:
    cursor.execute(f"DELETE FROM {t[0]}")
conn.commit()
conn.close()
print('Database cleared')
