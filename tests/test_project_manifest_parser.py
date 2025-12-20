import inspect
import pytest

from src.project_manifest_parser import ProjectManifestParser
from tests.dummy_logger import DummyLogger

test_manifests_dir = "tests/test_project_manifest_parser_test_manifests"
logger = DummyLogger()

def test_valid():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is True
    assert parser.get_packages() == [
            { "path" : "cmake/script_a"           , "url" : "https://example.com/script_a.git"      , "ref" : "v3.5.2"                                    , "cached" : False    },
            { "path" : "src/bsw/package_a"        , "url" : "https://example.com/package_a.git"     , "ref" : "v1.0.0"                                    , "cached" : False    },
            { "path" : "src/bsw/package_b"        , "url" : "https://example.com/package_b.git"     , "ref" : "main"                                      , "cached" : False    },
            { "path" : "src/bsw/package_c"        , "url" : "https://example.com/package_c.git"     , "ref" : "19a22417"                                  , "cached" : False    },
            { "path" : "src/bsw/package_d"        , "url" : "https://example.com/package_d.git"     , "ref" : "12a2541705e783112cb894a8232bd1f19caaced1"  , "cached" : False    },
            { "path" : "tests/bsw/test_package_a" , "url" : "https://example.com/test_package_a.git", "ref" : "v1.0.0"                                    , "cached" : False    },
            { "path" : "tests/bsw/test_package_b" , "url" : "https://example.com/test_package_b.git", "ref" : "main"                                      , "cached" : False    },
            { "path" : "tests/bsw/test_package_c" , "url" : "https://example.com/test_package_c.git", "ref" : "12a645f2"                                  , "cached" : False    },
            { "path" : "tests/bsw/test_package_d" , "url" : "https://example.com/test_package_d.git", "ref" : "1573765705e783112cb894a8232bd1f14676547a"  , "cached" : False    },
            { "path" : "tools/tool_a"             , "url" : "https://example.com/tool_a.git"        , "ref" : "v2.1.0"                                    , "cached" : True     },
    ]


def test_file_does_not_exist():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False


def test_invalid_toml_syntax():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_no_array_named_packages():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_packages_not_an_array():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_package_not_a_table():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_package_not_all_keys():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_a_string():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_pathlike_has_backslash():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_pathlike_has_current_directory_reference():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_pathlike_has_empty_segment():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_pathlike_has_parent_directory_reference():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_pathlike_is_absolute_with_drive():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_pathlike_is_absolute_without_drive():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_path_not_pathlike_is_empty():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_ref_empty():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_ref_has_space():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_ref_not_a_string():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_ref_sha_too_short():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_url_empty():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_url_no_git_suffix():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_url_no_host():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_url_no_http_prefix():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_url_not_a_string():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_cached_not_a_bool():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_duplicate_path():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False

def test_invalid_duplicate_url():
    parser = ProjectManifestParser(
        logger=logger,
        manifest_dir=test_manifests_dir,
        manifest_name=f"{inspect.currentframe().f_code.co_name}.toml",
    )

    parser.run()

    assert parser.get_success() is False
