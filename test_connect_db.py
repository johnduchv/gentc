import os
from dotenv import load_dotenv
import mysql.connector

load_dotenv()  # nếu bạn đang dùng .env

try:
    conn = mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "3306"),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASS", ""),
        database=os.getenv("DB_NAME", ""),
    )
    if conn.is_connected():
        print(" Kết nối MySQL thành công!")
    else:
        print(" Kết nối thất bại.")

    conn.close()
except mysql.connector.Error as e:
    print(f"Lỗi: {e}")
