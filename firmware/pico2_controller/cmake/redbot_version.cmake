# Writes OUTPUT with REDBOT_FIRMWARE_VERSION from `git describe`, rewriting the
# header only when the version changes. The value must stay within the
# TEL_INFO_ACK limit of 48 printable ASCII characters without spaces.
set(version "unknown")
if(GIT_EXECUTABLE)
    execute_process(
        COMMAND "${GIT_EXECUTABLE}" describe --tags --always --dirty
        WORKING_DIRECTORY "${SOURCE_DIR}"
        RESULT_VARIABLE result
        OUTPUT_VARIABLE described
        OUTPUT_STRIP_TRAILING_WHITESPACE
        ERROR_QUIET
    )
    if(result EQUAL 0 AND NOT described STREQUAL "")
        set(version "${described}")
    endif()
endif()
string(REGEX REPLACE "[^A-Za-z0-9._+-]" "_" version "${version}")
string(SUBSTRING "${version}" 0 48 version)

set(content "#define REDBOT_FIRMWARE_VERSION \"${version}\"\n")
set(existing "")
if(EXISTS "${OUTPUT}")
    file(READ "${OUTPUT}" existing)
endif()
if(NOT existing STREQUAL content)
    file(WRITE "${OUTPUT}" "${content}")
endif()
