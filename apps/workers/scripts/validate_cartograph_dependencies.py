
import tempfile
from pathlib import Path

from forgegraph_worker.cartograph.dependency_analyzer import (
    analyze_dependencies,
)


def make_file(root: Path, relative_path: str, content: str) -> None:
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def parsed_file(
    file_path: str,
    language: str,
    imports: list[str],
) -> dict:
    return {
        "file_path": file_path,
        "language": language,
        "imports": [
            {
                "statement": statement,
                "start_line": line,
            }
            for line, statement in enumerate(imports, start=1)
        ],
    }


def main() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)

        # -------------------------------------------------------------
        # Python fixtures
        # -------------------------------------------------------------

        make_file(root, "python_app/main.py", "")
        make_file(root, "python_app/services/user.py", "")
        make_file(root, "python_app/models/user.py", "")

        # Nested Python source-root fixtures.
        make_file(root, "backend/app/api/v1/auth.py", "")
        make_file(root, "backend/app/api/v1/dependencies.py", "")
        make_file(root, "backend/app/core/database.py", "")
        make_file(root, "backend/app/models/__init__.py", "")
        make_file(root, "backend/app/services/auth_service.py", "")

        # -------------------------------------------------------------
        # TypeScript fixtures
        # -------------------------------------------------------------

        make_file(root, "web/src/index.ts", "")
        make_file(root, "web/src/services/user.ts", "")
        make_file(root, "web/src/components/user.tsx", "")
        make_file(root, "web/src/components/index.tsx", "")
        make_file(root, "web/src/utils/format.ts", "")

        # -------------------------------------------------------------
        # Java fixtures
        # -------------------------------------------------------------

        make_file(root, "java_app/com/example/UserService.java", "")
        make_file(root, "java_app/com/example/UserController.java", "")
        make_file(
            root,
            "java_app/com/example/services/AuthService.java",
            "",
        )
        make_file(
            root,
            "java_app/com/example/services/PaymentService.java",
            "",
        )
        make_file(
            root,
            "java_app/com/example/services/internal/InternalHelper.java",
            "",
        )
        make_file(root, "java_app/com/example/Constants.java", "")
        make_file(
            root,
            "enterprise/src/main/java/com/acme/AppController.java",
            "",
        )
        make_file(
            root,
            "enterprise/src/main/java/com/acme/UserService.java",
            "",
        )
        make_file(
            root,
            "enterprise/src/main/java/com/acme/Constants.java",
            "",
        )

        # -------------------------------------------------------------
        # C / C++ fixtures
        # -------------------------------------------------------------

        make_file(root, "cpp_app/src/main.cpp", "")
        make_file(root, "cpp_app/include/user.hpp", "")
        make_file(root, "cpp_app/include/nested/auth.hpp", "")
        make_file(root, "cpp_app/include/common/config.hpp", "")

        # -------------------------------------------------------------
        # Go fixtures
        # -------------------------------------------------------------

        make_file(root, "go_app/go.mod", "module example.com/myapp\n")
        make_file(root, "go_app/main.go", "")
        make_file(root, "go_app/internal/user/user.go", "")

        # -------------------------------------------------------------
        # Rust fixtures
        # -------------------------------------------------------------

        make_file(root, "rust_app/src/main.rs", "")
        make_file(root, "rust_app/src/user.rs", "")
        make_file(root, "rust_app/src/services/mod.rs", "")
        make_file(root, "rust_app/src/services/auth.rs", "")
        make_file(root, "rust_app/src/services/models.rs", "")

        # -------------------------------------------------------------
        # Parsed files
        # -------------------------------------------------------------

        files = [
            # Python: root-relative imports.
            parsed_file(
                "python_app/main.py",
                "python",
                [
                    "from services import user",
                    "from models.user import User",
                    "import external_package",
                ],
            ),
            parsed_file("python_app/services/user.py", "python", []),
            parsed_file("python_app/models/user.py", "python", []),

            # Python: nested backend source-root imports.
            parsed_file(
                "backend/app/api/v1/auth.py",
                "python",
                [
                    "from app.core.database import get_db",
                    "from app.models import User",
                    "from app.services.auth_service import login_user",
                    "from .dependencies import require_permissions",
                ],
            ),
            parsed_file(
                "backend/app/api/v1/dependencies.py",
                "python",
                [],
            ),
            parsed_file(
                "backend/app/core/database.py",
                "python",
                [],
            ),
            parsed_file(
                "backend/app/models/__init__.py",
                "python",
                [],
            ),
            parsed_file(
                "backend/app/services/auth_service.py",
                "python",
                [],
            ),

            # TypeScript: relative imports, aliases, exports,
            # directory index resolution, dynamic imports and require.
            parsed_file(
                "web/src/index.ts",
                "typescript",
                [
                    "import { UserService } from './services/user'",
                    "export { UserComponent } from './components/user'",
                    "import axios from 'axios'",
                    "import { format } from '@/utils/format'",
                    "import { UserComponent as Component } from '~/components/user'",
                    "import Components from '@/components'",
                    "import('./services/user')",
                    "require('./components/user')",
                ],
            ),
            parsed_file("web/src/services/user.ts", "typescript", []),
            parsed_file("web/src/components/user.tsx", "tsx", []),
            parsed_file("web/src/components/index.tsx", "tsx", []),
            parsed_file("web/src/utils/format.ts", "typescript", []),

            # Java.
            parsed_file(
                "java_app/com/example/UserController.java",
                "java",
                [
                    "import com.example.UserService;",
                    "import com.example.services.*;",
                    "import static com.example.Constants.MAX_VALUE;",
                    "import static com.example.Constants.*;",
                    "import com.external.MissingService;",
                ],
            ),
            parsed_file("java_app/com/example/UserService.java", "java", []),
            parsed_file(
                "java_app/com/example/services/AuthService.java",
                "java",
                [],
            ),
            parsed_file(
                "java_app/com/example/services/PaymentService.java",
                "java",
                [],
            ),
            parsed_file(
                "java_app/com/example/services/internal/InternalHelper.java",
                "java",
                [],
            ),
            parsed_file("java_app/com/example/Constants.java", "java", []),
            parsed_file(
                "enterprise/src/main/java/com/acme/AppController.java",
                "java",
                [
                    "import com.acme.UserService;",
                    "import static com.acme.Constants.MAX_VALUE;",
                ],
            ),
            parsed_file(
                "enterprise/src/main/java/com/acme/UserService.java",
                "java",
                [],
            ),
            parsed_file(
                "enterprise/src/main/java/com/acme/Constants.java",
                "java",
                [],
            ),

            # C++: standard, local, nested, include-directory and missing.
            parsed_file(
                "cpp_app/src/main.cpp",
                "cpp",
                [
                    "#include <iostream>",
                    "#include <vector>",
                    '#include "../include/user.hpp"',
                    '#include "../include/nested/auth.hpp"',
                    "#include <common/config.hpp>",
                    '#include "missing.hpp"',
                ],
            ),
            parsed_file("cpp_app/include/user.hpp", "cpp", []),
            parsed_file("cpp_app/include/nested/auth.hpp", "cpp", []),
            parsed_file("cpp_app/include/common/config.hpp", "cpp", []),

            # Go.
            parsed_file(
                "main.go",
                "go",
                [
                    'import "example.com/myapp/internal/user"',
                    'import "github.com/external/library"',
                ],
            ),
            parsed_file("internal/user/user.go", "go", []),

            # Rust.
            parsed_file(
                "rust_app/src/main.rs",
                "rust",
                [
                    "use crate::user;",
                    "mod services;",
                    "use crate::services::auth::AuthService;",
                ],
            ),
            parsed_file("rust_app/src/user.rs", "rust", []),
            parsed_file(
                "rust_app/src/services/mod.rs",
                "rust",
                [
                    "use self::auth::AuthService;",
                    "use super::user::User;",
                ],
            ),
            parsed_file("rust_app/src/services/auth.rs", "rust", []),
            parsed_file("rust_app/src/services/models.rs", "rust", []),
        ]

        # -------------------------------------------------------------
        # Analyze dependencies
        # -------------------------------------------------------------

        result = analyze_dependencies(
            parsed_files=files,
            source_root=str(root / "go_app"),
            include_dirs=["cpp_app/include"],
        )

        print("\nDEPENDENCY VALIDATION")
        print("=" * 65)

        for edge in result["edges"]:
            print(
                f'{edge["language"]:12} '
                f'{edge["source"]} -> {edge["target"]}'
            )

        print("\nUNRESOLVED IMPORTS")
        print("=" * 65)

        for item in result["unresolved_imports"]:
            print(
                f'{item["language"]:12} '
                f'{item["source"]}: {item["statement"]}'
            )

        print("\nEXTERNAL IMPORTS")
        print("=" * 65)

        for item in result["external_imports"]:
            print(
                f'{item["language"]:12} '
                f'{item["source"]}: {item["statement"]}'
            )

        print("\nSUMMARY")
        print("=" * 65)
        print(f'Nodes:      {result["node_count"]}')
        print(f'Edges:      {result["edge_count"]}')
        print(f'Unresolved: {result["unresolved_count"]}')
        print(f'External:   {result["external_count"]}')

        # -------------------------------------------------------------
        # Expected dependency edges
        # -------------------------------------------------------------

        expected_edges = {
            # Python: root-relative imports.
            ("python_app/main.py", "python_app/services/user.py"),
            ("python_app/main.py", "python_app/models/user.py"),

            # Python: nested backend imports.
            (
                "backend/app/api/v1/auth.py",
                "backend/app/core/database.py",
            ),
            (
                "backend/app/api/v1/auth.py",
                "backend/app/models/__init__.py",
            ),
            (
                "backend/app/api/v1/auth.py",
                "backend/app/services/auth_service.py",
            ),
            (
                "backend/app/api/v1/auth.py",
                "backend/app/api/v1/dependencies.py",
            ),

            # TypeScript: relative imports and exports.
            ("web/src/index.ts", "web/src/services/user.ts"),
            ("web/src/index.ts", "web/src/components/user.tsx"),

            # TypeScript: @/ and ~/ aliases.
            ("web/src/index.ts", "web/src/utils/format.ts"),

            # TypeScript: directory index resolution.
            ("web/src/index.ts", "web/src/components/index.tsx"),

            # Java: explicit and wildcard imports.
            (
                "java_app/com/example/UserController.java",
                "java_app/com/example/UserService.java",
            ),
            (
                "java_app/com/example/UserController.java",
                "java_app/com/example/services/AuthService.java",
            ),
            (
                "java_app/com/example/UserController.java",
                "java_app/com/example/services/PaymentService.java",
            ),
            (
                "java_app/com/example/UserController.java",
                "java_app/com/example/Constants.java",
            ),
            (
                "enterprise/src/main/java/com/acme/AppController.java",
                "enterprise/src/main/java/com/acme/UserService.java",
            ),
            (
                "enterprise/src/main/java/com/acme/AppController.java",
                "enterprise/src/main/java/com/acme/Constants.java",
            ),

            # C++.
            ("cpp_app/src/main.cpp", "cpp_app/include/user.hpp"),
            (
                "cpp_app/src/main.cpp",
                "cpp_app/include/nested/auth.hpp",
            ),
            (
                "cpp_app/src/main.cpp",
                "cpp_app/include/common/config.hpp",
            ),

            # Go.
            ("main.go", "internal/user/user.go"),

            # Rust.
            ("rust_app/src/main.rs", "rust_app/src/user.rs"),
            (
                "rust_app/src/main.rs",
                "rust_app/src/services/mod.rs",
            ),
            (
                "rust_app/src/main.rs",
                "rust_app/src/services/auth.rs",
            ),
            (
                "rust_app/src/services/mod.rs",
                "rust_app/src/services/auth.rs",
            ),
            (
                "rust_app/src/services/mod.rs",
                "rust_app/src/user.rs",
            ),
        }

        actual_edges = {
            (edge["source"], edge["target"])
            for edge in result["edges"]
        }

        missing = expected_edges - actual_edges

        # -------------------------------------------------------------
        # Import classification validation
        # -------------------------------------------------------------

        unresolved_statements = {
            item["statement"]
            for item in result["unresolved_imports"]
        }

        external_statements = {
            item["statement"]
            for item in result["external_imports"]
        }

        # Standard C/C++ library headers.
        system_headers = {
            "#include <iostream>",
            "#include <vector>",
        }

        missing_external_headers = (
            system_headers - external_statements
        )

        incorrectly_unresolved_system_headers = (
            system_headers & unresolved_statements
        )

        if missing_external_headers:
            print(
                "\nFAILED: System headers missing "
                "from external imports"
            )

            for statement in sorted(missing_external_headers):
                print(f"  {statement}")

        if incorrectly_unresolved_system_headers:
            print(
                "\nFAILED: System headers incorrectly "
                "marked unresolved"
            )

            for statement in sorted(
                incorrectly_unresolved_system_headers
            ):
                print(f"  {statement}")

        if '#include "missing.hpp"' not in unresolved_statements:
            print(
                "\nFAILED: Missing local header "
                "was not reported unresolved"
            )

            raise SystemExit(1)

        if missing:
            print("\nFAILED: Missing expected dependency edges")

            for source, target in sorted(missing):
                print(f"  {source} -> {target}")

        # -------------------------------------------------------------
        # Final assertions
        # -------------------------------------------------------------

        if (
            missing
            or missing_external_headers
            or incorrectly_unresolved_system_headers
        ):
            raise SystemExit(1)

        print("\nPASSED: All expected dependency edges resolved.")
        print("PASSED: Python root-relative imports resolved.")
        print("PASSED: Nested backend Python imports resolved.")
        print("PASSED: TypeScript relative imports resolved.")
        print("PASSED: TypeScript @/ aliases resolved.")
        print("PASSED: TypeScript ~/ aliases resolved.")
        print("PASSED: TypeScript directory index resolved.")
        print("PASSED: Dynamic imports and require() resolved.")
        print("PASSED: Java imports resolved.")
        print("PASSED: C/C++ local and configured includes resolved.")
        print("PASSED: System headers classified as external.")
        print("PASSED: System headers are not unresolved imports.")
        print("PASSED: Missing local headers remain unresolved.")
        print("PASSED: Go imports resolved.")
        print("PASSED: Rust imports resolved.")


if __name__ == "__main__":
    main()
