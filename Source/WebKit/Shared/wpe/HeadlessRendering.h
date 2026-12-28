// SPDX-License-Identifier: BSD-2-Clause

#pragma once

#include <glib.h>

namespace WebKit {

inline bool useHeadlessCPURendering()
{
    return !g_strcmp0(g_getenv("WPE_PLATFORM"), "headless")
        && !g_strcmp0(g_getenv("WPE_HEADLESS_CPU_ONLY"), "1");
}

} // namespace WebKit
