
from forgegraph_worker.cartograph.parser import parse_source

SAMPLES = {
    "sample.py": b"""
class User:
    def get_profile(self):
        return None

class Admin(User):
    def get_admin(self):
        user = User()
        return user.get_profile()

def create_user():
    return User()
""",
    "sample.ts": b"""
class UserService {
    getUser() {
        return null;
    }
}

function createUser() {
    return null;
}
""",
    "Sample.java": b"""
class UserService {
    void getUser() {}
}

class UserController {}
""",
    "sample.cpp": b"""
class UserService {
public:
    void getUser() {}
};

void createUser() {}
""",
    "sample.go": b"""
package main

func getUser() {}

func createUser() {}
""",
    "sample.rs": b"""
struct UserService {
    id: i32,
}

impl UserService {
    fn get_user(&self) {}
}

fn create_user() {}
""",
}

def main() -> None:
    failures = []
    for file_path, source in SAMPLES.items():
        try:
            result = parse_source(file_path, source)
            symbols = result["symbols"]
            print(f"\n{'=' * 50}")
            print(f"File: {file_path}")
            print(f"Language: {result['language']}")
            print(f"Syntax errors: {result['has_syntax_errors']}")
            print(f"Symbol count: {result['symbol_count']}")
            print(f"Import count: {result['import_count']}")
            for symbol in symbols:
                print(f"  {symbol['kind']}: {symbol['qualified_name']}")
                for child in symbol["children"]:
                    print(f"    {child['kind']}: {child['qualified_name']}")
            if not symbols:
                failures.append(f"{file_path}: no symbols extracted")
            if result["has_syntax_errors"]:
                failures.append(f"{file_path}: unexpected syntax errors")
        except (ValueError, TypeError, OSError, RuntimeError, KeyError) as exc:
            failures.append(f"{file_path}: {exc}")
    print(f"\n{'=' * 50}")
    print("VALIDATION RESULT")
    if failures:
        for failure in failures:
            print(f"FAILED: {failure}")
        raise SystemExit(1)
    print("All language smoke tests passed.")

if __name__ == "__main__":
    main()
