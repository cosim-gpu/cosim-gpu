# SPDX-License-Identifier: Apache-2.0

# GCC diagnoses the discarded eventfd read and optional PCI BAR window
# in rocjitsu's VFIO transport. Keep both warnings visible under -Werror.
function(cosim_rocjitsu_vfio_gcc_compat)
    if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU" AND TARGET rocjitsu_vmm_vfu)
        target_compile_options(rocjitsu_vmm_vfu PRIVATE
            -Wno-error=unused-result -Wno-error=maybe-uninitialized)
    endif()
endfunction()

cmake_language(DEFER CALL cosim_rocjitsu_vfio_gcc_compat)
