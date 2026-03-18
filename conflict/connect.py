from neo4j import GraphDatabase
import os
from dotenv import load_dotenv

# Load biến môi trường
load_dotenv()
URI = os.getenv("NEO4J_URI")
USERNAME = os.getenv("NEO4J_USERNAME")
PASSWORD = os.getenv("NEO4J_PASSWORD")


class Neo4jConnector:
    def __init__(self, uri, username, password):
        self.driver = GraphDatabase.driver(uri, auth=(username, password))

    def close(self):
        self.driver.close()

    def run_query(self, query, parameters=None):
        with self.driver.session() as session:
            result = session.run(query, parameters)
            return [record.data() for record in result]


if __name__ == "__main__":
    # Khởi tạo connector
    neo4j_conn = Neo4jConnector(URI, USERNAME, PASSWORD)

    # Test query
    test_query = """
    CREATE (n:TestNode {name: $name})
    RETURN n
    """

    result = neo4j_conn.run_query(test_query, {"name": "Hello Neo4j"})
    print("Query result:", result)

    # Đóng kết nối
    neo4j_conn.close()
