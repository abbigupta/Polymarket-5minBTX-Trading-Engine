import argparse
import json

from ml.training import train


parser = argparse.ArgumentParser(description="Train the chronological LightGBM residual model")
parser.add_argument("--database", default="data/terminal.db")
parser.add_argument("--output", default="data/models/current.joblib")
args = parser.parse_args()
print(json.dumps(train(args.database, args.output), indent=2))
