import { useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { Sparkles, Loader2 } from "lucide-react";
import { useAnalyzeProducts } from "@/hooks/use-products";

export function AnalyzeDialog() {
  const [open, setOpen] = useState(false);
  const [urls, setUrls] = useState("");
  const { mutate, isPending } = useAnalyzeProducts();

  const handleAnalyze = () => {
    const urlList = urls
      .split("\n")
      .map((u) => u.trim())
      .filter((u) => u.length > 0);

    if (urlList.length === 0) return;

    mutate(urlList, {
      onSuccess: () => {
        setOpen(false);
        setUrls("");
      },
    });
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button className="bg-primary hover:bg-primary/90 shadow-lg shadow-primary/20">
          <Sparkles className="mr-2 h-4 w-4" />
          Analyze New Products
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-[500px] border-border/50 bg-card/95 backdrop-blur-xl">
        <DialogHeader>
          <DialogTitle className="text-xl">Analyze Products</DialogTitle>
          <DialogDescription>
            Paste supplier URLs below (one per line). We'll scrape details and calculate demand.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-4">
          <div className="grid gap-2">
            <Label htmlFor="urls">Product URLs</Label>
            <Textarea
              id="urls"
              placeholder="https://supplier.com/product/1..."
              className="h-[200px] font-mono text-xs resize-none bg-background/50 focus:bg-background transition-colors"
              value={urls}
              onChange={(e) => setUrls(e.target.value)}
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)} disabled={isPending}>
            Cancel
          </Button>
          <Button onClick={handleAnalyze} disabled={isPending || !urls.trim()}>
            {isPending ? (
              <>
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                Analyzing...
              </>
            ) : (
              "Start Analysis"
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
