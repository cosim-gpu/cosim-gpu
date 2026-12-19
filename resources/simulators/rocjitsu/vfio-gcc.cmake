# SPDX-License-Identifier: Apache-2.0

# rocjitsu discards the result of its eventfd wakeup reads and writes.
function(cosim_rocjitsu_vfio_gcc_compat)
    if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU" AND TARGET rocjitsu_vmm_vfu)
        target_compile_options(rocjitsu_vmm_vfu PRIVATE -Wno-error=unused-result)
    endif()
endfunction()

cmake_language(DEFER CALL cosim_rocjitsu_vfio_gcc_compat)
