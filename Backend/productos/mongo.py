from pymongo import MongoClient
import os

client = MongoClient(
    os.environ.get('MONGO_URI', 'mongodb://localhost:27017/'),
    serverSelectionTimeoutMS=5000,
)
mongo_db = client[os.environ.get('MONGO_DB_NAME', 'renegados')]

# Helper to grab a specific collection
prod_collection = mongo_db["productos"]
inventory_reservations_collection = mongo_db["reservas_inventario"]
inventory_movements_collection = mongo_db["movimientos_inventario"]
strings_collection = mongo_db["strings"]
