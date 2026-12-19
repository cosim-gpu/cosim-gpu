// SPDX-License-Identifier: Apache-2.0
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include <hip/hip_runtime_api.h>
#include <rccl/rccl.h>

#define CHECK(call) do {                                                \
    auto status = (call);                                               \
    if (status != 0) {                                                  \
        std::fprintf(stderr, "%s failed (%d)\n", #call, status);        \
        std::exit(1);                                                   \
    }                                                                   \
} while (0)

struct Context {
    int ranks;
    int first;
    int count;
    std::vector<ncclComm_t> comms;
};

static void sync_all(const Context &ctx)
{
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(hipDeviceSynchronize());
    }
}

static bool check_buf(const char *op, int rank, const int32_t *got,
                      const int32_t *want, size_t n)
{
    for (size_t i = 0; i < n; ++i) {
        if (got[i] == want[i]) {
            continue;
        }
        std::fprintf(stderr, "[FAIL] %s r%d[%zu]: got %d want %d\n",
                     op, rank, i, got[i], want[i]);
        return false;
    }
    return true;
}

static bool run_all_reduce(const Context &ctx)
{
    constexpr size_t n = 16384;
    std::vector<int32_t *> dev(ctx.count);
    std::vector<int32_t> host(n), want(n);
    const int32_t rank_sum = ctx.ranks * (ctx.ranks + 1) / 2;

    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        for (size_t k = 0; k < n; ++k) {
            host[k] = (r + 1) + static_cast<int32_t>(k % 97);
        }
        CHECK(hipSetDevice(i));
        CHECK(hipMalloc(&dev[i], n * sizeof(int32_t)));
        CHECK(hipMemcpy(dev[i], host.data(), n * sizeof(int32_t),
                        hipMemcpyHostToDevice));
    }
    CHECK(ncclGroupStart());
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(ncclAllReduce(dev[i], dev[i], n, ncclInt32, ncclSum,
                            ctx.comms[i], nullptr));
    }
    CHECK(ncclGroupEnd());
    sync_all(ctx);

    for (size_t k = 0; k < n; ++k) {
        want[k] = rank_sum + ctx.ranks * static_cast<int32_t>(k % 97);
    }
    bool ok = true;
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(hipMemcpy(host.data(), dev[i], n * sizeof(int32_t),
                        hipMemcpyDeviceToHost));
        CHECK(hipFree(dev[i]));
        ok = check_buf("all_reduce", ctx.first + i, host.data(),
                       want.data(), n) && ok;
    }
    if (ok && ctx.first == 0) {
        std::printf("[OK] all_reduce (%zu ints, %d ranks)\n", n, ctx.ranks);
    }
    return ok;
}

static bool run_broadcast(const Context &ctx)
{
    constexpr size_t n = 16384;
    std::vector<int32_t *> dev(ctx.count);
    std::vector<int32_t> host(n), want(n);

    for (size_t k = 0; k < n; ++k) {
        want[k] = 0x10000 + static_cast<int32_t>(k);
    }
    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        std::fill(host.begin(), host.end(), -1);
        const int32_t *src = (r == 0) ? want.data() : host.data();
        CHECK(hipSetDevice(i));
        CHECK(hipMalloc(&dev[i], n * sizeof(int32_t)));
        CHECK(hipMemcpy(dev[i], src, n * sizeof(int32_t),
                        hipMemcpyHostToDevice));
    }
    CHECK(ncclGroupStart());
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(ncclBroadcast(dev[i], dev[i], n, ncclInt32, 0,
                            ctx.comms[i], nullptr));
    }
    CHECK(ncclGroupEnd());
    sync_all(ctx);

    bool ok = true;
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(hipMemcpy(host.data(), dev[i], n * sizeof(int32_t),
                        hipMemcpyDeviceToHost));
        CHECK(hipFree(dev[i]));
        ok = check_buf("broadcast", ctx.first + i, host.data(),
                       want.data(), n) && ok;
    }
    if (ok && ctx.first == 0) {
        std::printf("[OK] broadcast (%zu ints, %d ranks)\n", n, ctx.ranks);
    }
    return ok;
}

static bool run_reduce(const Context &ctx)
{
    constexpr size_t n = 16384;
    const int root = ctx.ranks - 1;
    std::vector<int32_t *> send(ctx.count), recv(ctx.count);
    std::vector<int32_t> host(n), want(n);
    const int32_t rank_sum = ctx.ranks * (ctx.ranks + 1) / 2;

    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        for (size_t k = 0; k < n; ++k) {
            host[k] = (r + 1) * 3 + static_cast<int32_t>(k % 53);
        }
        CHECK(hipSetDevice(i));
        CHECK(hipMalloc(&send[i], n * sizeof(int32_t)));
        CHECK(hipMalloc(&recv[i], n * sizeof(int32_t)));
        CHECK(hipMemcpy(send[i], host.data(), n * sizeof(int32_t),
                        hipMemcpyHostToDevice));
        CHECK(hipMemset(recv[i], 0xff, n * sizeof(int32_t)));
    }
    CHECK(ncclGroupStart());
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(ncclReduce(send[i], recv[i], n, ncclInt32, ncclSum, root,
                         ctx.comms[i], nullptr));
    }
    CHECK(ncclGroupEnd());
    sync_all(ctx);

    for (size_t k = 0; k < n; ++k) {
        want[k] = 3 * rank_sum + ctx.ranks * static_cast<int32_t>(k % 53);
    }
    bool ok = true;
    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        CHECK(hipSetDevice(i));
        if (r == root) {
            CHECK(hipMemcpy(host.data(), recv[i], n * sizeof(int32_t),
                            hipMemcpyDeviceToHost));
            ok = check_buf("reduce", r, host.data(), want.data(), n) && ok;
        }
        CHECK(hipFree(send[i]));
        CHECK(hipFree(recv[i]));
    }
    if (ok && ctx.first == 0) {
        std::printf("[OK] reduce (%zu ints, root %d)\n", n, root);
    }
    return ok;
}

static bool run_all_gather(const Context &ctx)
{
    constexpr size_t chunk = 1024;
    const size_t total = static_cast<size_t>(ctx.ranks) * chunk;
    std::vector<int32_t *> send(ctx.count), recv(ctx.count);
    std::vector<int32_t> hsend(chunk), hrecv(total), want(total);

    for (int c = 0; c < ctx.ranks; ++c) {
        for (size_t k = 0; k < chunk; ++k) {
            want[static_cast<size_t>(c) * chunk + k] =
                (c << 16) | static_cast<int32_t>(k);
        }
    }
    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        for (size_t k = 0; k < chunk; ++k) {
            hsend[k] = (r << 16) | static_cast<int32_t>(k);
        }
        CHECK(hipSetDevice(i));
        CHECK(hipMalloc(&send[i], chunk * sizeof(int32_t)));
        CHECK(hipMalloc(&recv[i], total * sizeof(int32_t)));
        CHECK(hipMemcpy(send[i], hsend.data(), chunk * sizeof(int32_t),
                        hipMemcpyHostToDevice));
        CHECK(hipMemset(recv[i], 0xff, total * sizeof(int32_t)));
    }
    CHECK(ncclGroupStart());
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(ncclAllGather(send[i], recv[i], chunk, ncclInt32,
                            ctx.comms[i], nullptr));
    }
    CHECK(ncclGroupEnd());
    sync_all(ctx);

    bool ok = true;
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(hipMemcpy(hrecv.data(), recv[i], total * sizeof(int32_t),
                        hipMemcpyDeviceToHost));
        CHECK(hipFree(send[i]));
        CHECK(hipFree(recv[i]));
        ok = check_buf("all_gather", ctx.first + i, hrecv.data(),
                       want.data(), total) && ok;
    }
    if (ok && ctx.first == 0) {
        std::printf("[OK] all_gather (%zu ints/rank, %d ranks)\n",
                    chunk, ctx.ranks);
    }
    return ok;
}

static bool run_reduce_scatter(const Context &ctx)
{
    constexpr size_t chunk = 1024;
    const size_t total = static_cast<size_t>(ctx.ranks) * chunk;
    const int32_t rank_sum = ctx.ranks * (ctx.ranks + 1) / 2;
    std::vector<int32_t *> send(ctx.count), recv(ctx.count);
    std::vector<int32_t> hsend(total), hrecv(chunk), want(chunk);

    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        for (int c = 0; c < ctx.ranks; ++c) {
            for (size_t k = 0; k < chunk; ++k) {
                hsend[static_cast<size_t>(c) * chunk + k] =
                    (r + 1) + c * 10 + static_cast<int32_t>(k % 31);
            }
        }
        CHECK(hipSetDevice(i));
        CHECK(hipMalloc(&send[i], total * sizeof(int32_t)));
        CHECK(hipMalloc(&recv[i], chunk * sizeof(int32_t)));
        CHECK(hipMemcpy(send[i], hsend.data(), total * sizeof(int32_t),
                        hipMemcpyHostToDevice));
        CHECK(hipMemset(recv[i], 0xff, chunk * sizeof(int32_t)));
    }
    CHECK(ncclGroupStart());
    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(ncclReduceScatter(send[i], recv[i], chunk, ncclInt32, ncclSum,
                                ctx.comms[i], nullptr));
    }
    CHECK(ncclGroupEnd());
    sync_all(ctx);

    bool ok = true;
    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        for (size_t k = 0; k < chunk; ++k) {
            want[k] = rank_sum +
                ctx.ranks * (r * 10 + static_cast<int32_t>(k % 31));
        }
        CHECK(hipSetDevice(i));
        CHECK(hipMemcpy(hrecv.data(), recv[i], chunk * sizeof(int32_t),
                        hipMemcpyDeviceToHost));
        CHECK(hipFree(send[i]));
        CHECK(hipFree(recv[i]));
        ok = check_buf("reduce_scatter", r, hrecv.data(),
                       want.data(), chunk) && ok;
    }
    if (ok && ctx.first == 0) {
        std::printf("[OK] reduce_scatter (%zu ints/rank, %d ranks)\n",
                    chunk, ctx.ranks);
    }
    return ok;
}

static bool run_send_recv(const Context &ctx)
{
    constexpr size_t n = 4096;
    std::vector<int32_t *> send(ctx.count), recv(ctx.count);
    std::vector<int32_t> hsend(n), hrecv(n), want(n);

    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        for (size_t k = 0; k < n; ++k) {
            hsend[k] = (r + 1) * 1000 + static_cast<int32_t>(k % 127);
        }
        CHECK(hipSetDevice(i));
        CHECK(hipMalloc(&send[i], n * sizeof(int32_t)));
        CHECK(hipMalloc(&recv[i], n * sizeof(int32_t)));
        CHECK(hipMemcpy(send[i], hsend.data(), n * sizeof(int32_t),
                        hipMemcpyHostToDevice));
        CHECK(hipMemset(recv[i], 0xff, n * sizeof(int32_t)));
    }
    CHECK(ncclGroupStart());
    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        const int next = (r + 1) % ctx.ranks;
        const int prev = (r + ctx.ranks - 1) % ctx.ranks;
        CHECK(hipSetDevice(i));
        CHECK(ncclSend(send[i], n, ncclInt32, next, ctx.comms[i], nullptr));
        CHECK(ncclRecv(recv[i], n, ncclInt32, prev, ctx.comms[i], nullptr));
    }
    CHECK(ncclGroupEnd());
    sync_all(ctx);

    bool ok = true;
    for (int i = 0; i < ctx.count; ++i) {
        const int r = ctx.first + i;
        const int prev = (r + ctx.ranks - 1) % ctx.ranks;
        for (size_t k = 0; k < n; ++k) {
            want[k] = (prev + 1) * 1000 + static_cast<int32_t>(k % 127);
        }
        CHECK(hipSetDevice(i));
        CHECK(hipMemcpy(hrecv.data(), recv[i], n * sizeof(int32_t),
                        hipMemcpyDeviceToHost));
        CHECK(hipFree(send[i]));
        CHECK(hipFree(recv[i]));
        ok = check_buf("send_recv", r, hrecv.data(), want.data(), n) && ok;
    }
    if (ok && ctx.first == 0) {
        std::printf("[OK] send_recv (%zu ints, %d ranks)\n", n, ctx.ranks);
    }
    return ok;
}

int main(int argc, char **argv)
{
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    if (argc != 3 && argc != 4) {
        std::fprintf(stderr, "usage: %s <op|all> <ranks> [rank]\n", argv[0]);
        return 1;
    }
    const char *op = argv[1];
    const int ranks = std::atoi(argv[2]);
    const bool local = argc == 3;
    const int first = local ? 0 : std::atoi(argv[3]);
    const int count = local ? ranks : 1;
    if (ranks < 2 || first < 0 || first >= ranks) {
        return 1;
    }

    Context ctx{ranks, first, count, std::vector<ncclComm_t>(count)};
    if (local) {
        int visible = 0;
        CHECK(hipGetDeviceCount(&visible));
        if (visible != count) {
            std::printf("Expected %d GPUs, HIP found %d\n", count, visible);
            return 1;
        }
        std::printf("RCCL collectives (%s) on %d local GPUs\n", op, count);
        CHECK(ncclCommInitAll(ctx.comms.data(), count, nullptr));
    } else {
        ncclUniqueId id;
        CHECK(hipSetDevice(0));
        CHECK(ncclGetUniqueId(&id));
        CHECK(ncclCommInitRank(&ctx.comms[0], ranks, id, first));
    }

    const struct {
        const char *name;
        bool (*fn)(const Context &);
    } ops[] = {
        {"all_reduce", run_all_reduce},
        {"broadcast", run_broadcast},
        {"reduce", run_reduce},
        {"all_gather", run_all_gather},
        {"reduce_scatter", run_reduce_scatter},
        {"send_recv", run_send_recv},
    };

    const bool all = std::strcmp(op, "all") == 0;
    bool matched = false;
    bool ok = true;
    for (const auto &entry : ops) {
        if (all || std::strcmp(op, entry.name) == 0) {
            matched = true;
            if (!entry.fn(ctx)) {
                ok = false;
            }
        }
    }
    if (!matched) {
        std::fprintf(stderr, "unknown RCCL op: %s\n", op);
        ok = false;
    }

    for (int i = 0; i < ctx.count; ++i) {
        CHECK(hipSetDevice(i));
        CHECK(ncclCommDestroy(ctx.comms[i]));
    }
    if (!ok) {
        return 1;
    }
    if (local) {
        std::printf("[PASS] RCCL collectives (%d GPUs)\n", count);
    }
    return 0;
}
