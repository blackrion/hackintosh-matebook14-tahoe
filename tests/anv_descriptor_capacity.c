// Standalone local hardware regression for a trusted Intel Vulkan ICD.
// A descriptor array at binding 480 must fit the same pool as at binding 0.
// Reset and issue the identical allocation again to exercise slot reuse.
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>
#include <stdio.h>
#include <dlfcn.h>
#define LOAD(N)                                  \
    PFN_vk##N N = (PFN_vk##N)get(inst, "vk" #N); \
    if (!N) {                                    \
        return 2;                                \
    }
#define CHECK(r)                                   \
    do {                                           \
        VkResult rc = (r);                         \
        if (rc != VK_SUCCESS) {                    \
            fprintf(stderr, "%s rc=%d\n", #r, rc); \
            return 3;                              \
        }                                          \
    } while (0)
int main(int argc, char **argv) {
    if (argc != 2 || argv[1][0] != '/') {
        fprintf(stderr, "Usage: %s ABSOLUTE_PATH_TO_ANV\n", argv[0]);
        return 2;
    }
    void *h = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!h) {
        fprintf(stderr, "%s\n", dlerror());
        return 2;
    }
    PFN_vkGetInstanceProcAddr get = (PFN_vkGetInstanceProcAddr)dlsym(h, "vk_icdGetInstanceProcAddr");
    if (!get)
        return 2;
    VkInstance inst = VK_NULL_HANDLE;
    LOAD(CreateInstance);
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .pApplicationName = "descriptor-contract",
                             .apiVersion = VK_API_VERSION_1_2};
    VkInstanceCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    CHECK(CreateInstance(&ici, NULL, &inst));
    LOAD(EnumeratePhysicalDevices);
    LOAD(GetPhysicalDeviceProperties);
    LOAD(CreateDevice);
    LOAD(DestroyInstance);
    LOAD(CreateDescriptorSetLayout);
    LOAD(CreateDescriptorPool);
    LOAD(AllocateDescriptorSets);
    LOAD(ResetDescriptorPool);
    LOAD(DestroyDescriptorSetLayout);
    LOAD(DestroyDescriptorPool);
    LOAD(DestroyDevice);
    uint32_t n = 1;
    VkPhysicalDevice gpu;
    CHECK(EnumeratePhysicalDevices(inst, &n, &gpu));
    if (n != 1)
        return 2;
    VkPhysicalDeviceProperties info;
    GetPhysicalDeviceProperties(gpu, &info);
    printf("driver id=%04x:%04x pcuuid=", info.vendorID, info.deviceID);
    for (unsigned i = 0; i < 16; i++)
        printf("%02x", info.pipelineCacheUUID[i]);
    puts("");
    float priority = 1.0;
    const char *ext = VK_EXT_MUTABLE_DESCRIPTOR_TYPE_EXTENSION_NAME;
    VkDeviceQueueCreateInfo dq = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &priority};
    VkPhysicalDeviceMutableDescriptorTypeFeaturesEXT feature = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MUTABLE_DESCRIPTOR_TYPE_FEATURES_EXT,
        .mutableDescriptorType = 1};
    VkDeviceCreateInfo di = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
                             .pNext = &feature,
                             .queueCreateInfoCount = 1,
                             .pQueueCreateInfos = &dq,
                             .enabledExtensionCount = 1,
                             .ppEnabledExtensionNames = &ext};
    VkDevice dev;
    CHECK(CreateDevice(gpu, &di, NULL, &dev));
    int fail = 0;
    for (unsigned sparse = 0; sparse <= 1; sparse++) {
        const uint32_t count = 256;
        VkDescriptorType allowed[] = {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
                                      VK_DESCRIPTOR_TYPE_STORAGE_TEXEL_BUFFER};
        VkMutableDescriptorTypeListEXT lists[] = {{2, allowed}, {0, NULL}};
        VkMutableDescriptorTypeCreateInfoEXT mi = {
            .sType = VK_STRUCTURE_TYPE_MUTABLE_DESCRIPTOR_TYPE_CREATE_INFO_EXT,
            .mutableDescriptorTypeListCount = 2,
            .pMutableDescriptorTypeLists = lists};
        VkDescriptorSetLayoutBinding b[] = {
            {sparse ? 480 : 0, VK_DESCRIPTOR_TYPE_MUTABLE_EXT, 128, VK_SHADER_STAGE_COMPUTE_BIT, NULL},
            {1, VK_DESCRIPTOR_TYPE_SAMPLER, 32, VK_SHADER_STAGE_COMPUTE_BIT, NULL}};
        VkDescriptorSetLayoutCreateInfo lci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                               .pNext = &mi,
                                               .bindingCount = 2,
                                               .pBindings = b};
        VkDescriptorSetLayout layout;
        CHECK(CreateDescriptorSetLayout(dev, &lci, NULL, &layout));
        VkDescriptorPoolSize sizes[] = {{VK_DESCRIPTOR_TYPE_MUTABLE_EXT, count * 128},
                                        {VK_DESCRIPTOR_TYPE_SAMPLER, count * 32}};
        VkDescriptorPoolCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
                                          .pNext = &mi,
                                          .maxSets = count,
                                          .poolSizeCount = 2,
                                          .pPoolSizes = sizes};
        VkDescriptorPool pool;
        CHECK(CreateDescriptorPool(dev, &pci, NULL, &pool));
        for (int pass = 0; pass < 2; pass++) {
            VkDescriptorSetAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
                                              .descriptorPool = pool,
                                              .descriptorSetCount = 1,
                                              .pSetLayouts = &layout};
            VkResult r = VK_SUCCESS;
            unsigned i;
            for (i = 0; i < count; i++) {
                VkDescriptorSet set;
                r = AllocateDescriptorSets(dev, &ai, &set);
                if (r != VK_SUCCESS)
                    break;
            }
            printf("%s pass=%d sets=%u/%u result=%d\n", sparse ? "sparse" : "dense", pass, i, count, r);
            if (i != count)
                fail = 1;
            CHECK(ResetDescriptorPool(dev, pool, 0));
        }
        DestroyDescriptorPool(dev, pool, NULL);
        DestroyDescriptorSetLayout(dev, layout, NULL);
    }
    DestroyDevice(dev, NULL);
    DestroyInstance(inst, NULL);
    return fail;
}
