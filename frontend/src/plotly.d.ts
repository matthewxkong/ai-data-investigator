declare module "plotly.js-basic-dist-min" {
  const Plotly: {
    newPlot(
      node: HTMLElement,
      data: object[],
      layout: object,
      config: object,
    ): Promise<HTMLElement>;
    Plots: { resize(node: HTMLElement): Promise<void> };
    purge(node: HTMLElement): void;
    downloadImage(
      node: HTMLElement,
      options: {
        format: "png";
        filename: string;
        width: number;
        height: number;
      },
    ): Promise<string>;
  };
  export default Plotly;
}
