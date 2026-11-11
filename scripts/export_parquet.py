import argparse

from storage import Database


parser = argparse.ArgumentParser(description="Export settled prediction rows to Parquet")
parser.add_argument("--database", default="data/terminal.db")
parser.add_argument("--output", default="data/predictions.parquet")
args = parser.parse_args()
database = Database(args.database)
try:
    print(database.export_parquet(args.output))
finally:
    database.close()
