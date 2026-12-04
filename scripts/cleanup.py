import os
import shutil

files_to_remove = [
    "src/baiaidle/codeidle.py",
    "src/baiaidle/hunt_analysis.py",
    "tests/test_missions_guard.py",
    "tests/conftest.py",
]

for f in files_to_remove:
    try:
        os.remove(f)
        print(f"Removed: {f}")
    except FileNotFoundError:
        print(f"Not found: {f}")
    except Exception as e:
        print(f"Error removing {f}: {e}")

# Reset config_user.json to original state
config_path = "config_user.json"
if os.path.exists(config_path):
    os.remove(config_path)
    print(f"Removed: {config_path}")

print("Cleanup complete")